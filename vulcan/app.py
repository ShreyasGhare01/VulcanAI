"""Core composition shared by every front end (the PySide6 app and the bridge server)."""

import os
from dataclasses import dataclass

from vulcan.cognition.context import (
    ActiveTaskProvider,
    AvailableCapabilitiesProvider,
    ContextAssemblyPipeline,
    CurrentConfigurationProvider,
    IdentityContextProvider,
    MemoryContextProvider,
    SessionContextProvider,
)
from vulcan.cognition.identity import IdentityProvider
from vulcan.cognition.planner import Planner
from vulcan.cognition.prompt_builder import PromptBuilder
from vulcan.cognition.router import CognitiveRouter
from vulcan.cognition.session import SessionManager
from vulcan.config import VulcanConfig
from vulcan.core.bootstrap import Bootstrapper
from vulcan.core.command_bus import ICommandBus
from vulcan.core.command_handlers import SystemCommandHandler
from vulcan.core.container import IServiceContainer
from vulcan.core.event_bus import IEventBus
from vulcan.core.permissions import PermissionGate
from vulcan.core.registry import ICapabilityRegistry
from vulcan.core.skills_loader import SkillLoader
from vulcan.memory.interfaces import IMemoryManager
from vulcan.memory.manager import MemoryManager
from vulcan.services.chroma import ChromaService, IChromaService
from vulcan.services.inference import IInferenceProvider, OllamaProvider
from vulcan.skills.filesystem import FilesystemSkill


@dataclass
class Core:
    """The running, UI-independent parts of Vulcan."""

    container: IServiceContainer
    config: VulcanConfig
    registry: ICapabilityRegistry
    inference_provider: IInferenceProvider
    memory_manager: MemoryManager
    router: CognitiveRouter
    permissions: PermissionGate

    def shutdown(self) -> None:
        """Lets in-flight memory extraction finish, then stops the background worker."""
        self.router.shutdown()


def build_core(
    inference_provider: IInferenceProvider | None = None,
    chroma_service: IChromaService | None = None,
) -> Core:
    """Boots Vulcan's core: config, buses, inference, memory and the cognitive loop.

    inference_provider and chroma_service default to the real Ollama and Chroma services;
    tests pass fakes.
    """
    # 1. Boot core subsystems
    container = Bootstrapper().boot()

    # 2. Extract configuration, buses, and registries
    config = container.resolve(VulcanConfig)
    event_bus = container.resolve(IEventBus)
    command_bus = container.resolve(ICommandBus)
    registry = container.resolve(ICapabilityRegistry)

    # 3. Instantiate and register infrastructure services
    if inference_provider is None:
        ollama = OllamaProvider(config.model)
        ollama.initialize()
        inference_provider = ollama
    container.register(IInferenceProvider, inference_provider)

    if chroma_service is None:
        chroma = ChromaService(config.chroma)
        chroma.initialize()
        chroma_service = chroma
    container.register(IChromaService, chroma_service)

    # 4. Perform dynamic skills loader scan with explicit injection
    skills_loader = SkillLoader(registry=registry)
    manifests = skills_loader.discover_and_register_all()
    # Every skill starts disabled; the HUD toolbox enables them (saved in the workspace).
    permissions = PermissionGate(
        registry, manifests, os.path.join(config.app.workspace_dir, "toolbox.json")
    )
    tools = {t.name: t.execute for t in FilesystemSkill(config.app.workspace_dir).tools}

    # 5. Initialize Persistent Memory Manager & Context
    memory_manager = MemoryManager(
        config=config,
        inference_provider=inference_provider,
        event_bus=event_bus,
        chroma_service=chroma_service,
    )
    container.register(IMemoryManager, memory_manager)

    # 6. Initialize the Cognitive Core
    session_manager = SessionManager(default_model=config.model.default_model)
    session_manager.create_session()  # Initialize first default session

    identity_provider = IdentityProvider(config)

    # Context gathering pipeline assembly
    context_pipeline = ContextAssemblyPipeline()
    context_pipeline.register_provider(SessionContextProvider(session_manager))
    # ApplicationStatusProvider is left out: host diagnostics don't help a chat reply and cost
    # prompt tokens on CPU. (Its import always failed before, so prompts never included it.)
    context_pipeline.register_provider(CurrentConfigurationProvider(config))
    context_pipeline.register_provider(AvailableCapabilitiesProvider(registry))
    context_pipeline.register_provider(ActiveTaskProvider(session_manager))
    context_pipeline.register_provider(IdentityContextProvider(identity_provider))
    context_pipeline.register_provider(MemoryContextProvider(memory_manager))

    router = CognitiveRouter(
        session_manager=session_manager,
        context_pipeline=context_pipeline,
        prompt_builder=PromptBuilder(),
        inference_provider=inference_provider,
        planner=Planner(inference_provider),
        command_bus=command_bus,
        event_bus=event_bus,
        memory_manager=memory_manager,
        disable_thinking=config.model.disable_thinking,
    )

    # Drain the offline memory queue in the background so startup isn't blocked by model calls.
    router.run_in_background(memory_manager.council.process_pending_queue)

    # Setup core system command handlers
    command_handler = SystemCommandHandler(command_bus, event_bus, permissions, tools)
    command_handler.initialize_standard_handlers()

    return Core(
        container=container,
        config=config,
        registry=registry,
        inference_provider=inference_provider,
        memory_manager=memory_manager,
        router=router,
        permissions=permissions,
    )
