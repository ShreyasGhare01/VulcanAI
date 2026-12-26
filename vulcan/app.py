"""Core composition shared by every front end (the PySide6 app and the bridge server)."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from vulcan.agents.framework import ITool, SkillContext
from vulcan.agents.personas import load_personas
from vulcan.agents.plugins import build_skills
from vulcan.cognition.context import (
    ActiveTaskProvider,
    AvailableCapabilitiesProvider,
    ContextAssemblyPipeline,
    ConversationSummaryProvider,
    CurrentConfigurationProvider,
    FileChangesProvider,
    IdentityContextProvider,
    MemoryContextProvider,
    SessionContextProvider,
    VaultKnowledgeProvider,
)
from vulcan.cognition.identity import IdentityProvider
from vulcan.cognition.planner import Planner
from vulcan.cognition.prompt_builder import PromptBuilder
from vulcan.cognition.reflection import NOTES_FILE, PersonaNotes, Reflector
from vulcan.cognition.router import CognitiveRouter
from vulcan.cognition.session import SessionManager
from vulcan.cognition.workflows import AgentAsker, WorkflowCoordinator
from vulcan.config import VulcanConfig
from vulcan.config.settings import vault_conflict
from vulcan.core.approvals import ApprovalBroker
from vulcan.core.bootstrap import Bootstrapper
from vulcan.core.command_bus import ICommandBus
from vulcan.core.command_handlers import SystemCommandHandler
from vulcan.core.container import IServiceContainer
from vulcan.core.event_bus import IEventBus
from vulcan.core.exceptions import ConfigurationError
from vulcan.core.permissions import PermissionGate
from vulcan.core.registry import ICapabilityRegistry
from vulcan.core.skills_loader import SkillLoader
from vulcan.memory.interfaces import IMemoryManager
from vulcan.memory.knowledge_vault import KnowledgeVault
from vulcan.memory.life_log_recorder import LifeLogRecorder
from vulcan.memory.manager import MemoryManager
from vulcan.memory.workflow_store import WorkflowStore
from vulcan.services.chroma import ChromaService, IChromaService
from vulcan.services.folder_watch import FolderWatcher, parse_folders
from vulcan.services.inference import IInferenceProvider, OllamaProvider
from vulcan.services.lists import ListService
from vulcan.services.reminders import BriefSources, ReminderService
from vulcan.services.weather import WeatherService
from vulcan.utils.logging import get_logger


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
    life_log: LifeLogRecorder
    # Consequential actions wait here for the user's approval; the bridge asks the user.
    approvals: ApprovalBroker
    # Runs the workflows "plan: <goal>" creates (ROADMAP Phase 5).
    workflows: WorkflowCoordinator
    # Looks back over Vulcan's history and suggests changes (ROADMAP Phase 8).
    reflector: Reflector
    # The user's personal vault as a read-only knowledge source; None when the feature is off.
    knowledge_vault: KnowledgeVault | None = None
    # Notes changed files in the folders the user chose (Phase 9); None when that's off.
    folder_watch: FolderWatcher | None = None
    # Writes the Life Log in the background.
    life_log_worker: ThreadPoolExecutor | None = None
    # Reminders, timers and the morning brief; the bridge shows them in the HUD.
    reminders: ReminderService | None = None
    lists: ListService | None = None
    # Every skill's tools, enabled or not, so the stop key can end one that is running.
    tools: list[ITool] = field(default_factory=list)

    def stop_tools(self) -> None:
        for tool in self.tools:
            tool.stop()

    def wait_for_background_tasks(self, timeout: float | None = None) -> None:
        """Blocks until queued memory work, and the Life Log entries it made, are written."""
        self.router.wait_for_background_tasks(timeout)
        if self.life_log_worker is not None:
            self.life_log_worker.submit(lambda: None).result(timeout)

    def shutdown(self) -> None:
        """Lets in-flight memory extraction finish, then stops the background workers."""
        self.workflows.stop()  # No new workflow step starts.
        self.approvals.close()  # Anything still waiting for approval is denied.
        self.stop_tools()
        self.workflows.close()
        if self.knowledge_vault is not None:
            self.knowledge_vault.stop()
        if self.folder_watch is not None:
            self.folder_watch.stop()
        if self.reminders is not None:
            self.reminders.stop()
        self.router.shutdown()
        if self.life_log_worker is not None:
            self.life_log_worker.shutdown(wait=True)  # Entries from the last memory work.


CHAT_SETTINGS_FILE = "chat_settings.json"


def load_chat_settings(workspace_dir: str) -> dict[str, Any]:
    """The HUD's chat settings saved in the workspace. summary_when_idle defaults to on."""
    settings: dict[str, Any] = {"summary_when_idle": True}
    try:
        saved = json.loads((Path(workspace_dir) / CHAT_SETTINGS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return settings
    if isinstance(saved, dict) and isinstance(saved.get("summary_when_idle"), bool):
        settings["summary_when_idle"] = saved["summary_when_idle"]
    return settings


def save_chat_settings(workspace_dir: str, settings: dict[str, Any]) -> None:
    path = Path(workspace_dir) / CHAT_SETTINGS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings, indent=2), encoding="utf-8")


def _open_knowledge_vault(
    config: VulcanConfig, chroma_service: IChromaService
) -> KnowledgeVault | None:
    """The personal vault named by config.knowledge.vault_path, or None if it's unset or unusable.

    Refused if Vulcan writes anywhere inside it (its own memory vault or Chroma folder), so the
    personal vault is never written to.
    """
    if not config.knowledge.vault_path:
        return None
    logger = get_logger("app")
    vault_path = os.path.realpath(os.path.expanduser(config.knowledge.vault_path))
    if not os.path.isdir(vault_path):
        logger.warning(f"Knowledge vault not found, feature off: {vault_path}")
        return None
    for written in (config.obsidian.vault_path, config.chroma.persist_directory):
        written_path = os.path.realpath(os.path.expanduser(written))
        try:
            common = os.path.commonpath([vault_path, written_path])
        except ValueError:  # different drives
            continue
        if common in (vault_path, written_path):
            logger.error(
                f"Knowledge vault {vault_path} overlaps {written_path}, which Vulcan writes to. "
                "Feature off."
            )
            return None
    return KnowledgeVault(vault_path, chroma_service)


def build_core(
    inference_provider: IInferenceProvider | None = None,
    chroma_service: IChromaService | None = None,
    warm_up: bool = False,
) -> Core:
    """Boots Vulcan's core: config, buses, inference, memory and the cognitive loop.

    inference_provider and chroma_service default to the real Ollama and Chroma services;
    tests pass fakes. warm_up has the model read the system prompt in the background now, so
    the first reply starts sooner (the bridge server does this).
    """
    # 1. Boot core subsystems
    container = Bootstrapper().boot()

    # 2. Extract configuration, buses, and registries
    config = container.resolve(VulcanConfig)
    # Vulcan writes in its own vault: never when that is the user's read-only vault, inside it
    # or around it, whichever way the paths were set.
    conflict = vault_conflict(config)
    if conflict is not None:
        raise ConfigurationError(conflict)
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
    # Vulcan's own files may sit in the workspace; the file writer must never touch them.
    own_files = [
        config.sqlite.db_path,
        config.sqlite.db_path + "-journal",
        config.sqlite.db_path + "-wal",
        config.chroma.persist_directory,
        os.path.join(config.app.workspace_dir, "toolbox.json"),
        os.path.join(config.app.workspace_dir, "bridge_token"),
        os.path.join(config.app.workspace_dir, CHAT_SETTINGS_FILE),
        # Lessons agents are given (Phase 8 reflection), and its temp file while saving.
        os.path.join(config.app.workspace_dir, NOTES_FILE),
        os.path.join(config.app.workspace_dir, Path(NOTES_FILE).with_suffix(".tmp").name),
    ]
    # Each skill's code comes from its manifest's entry point (vulcan/agents/plugins.py).
    skills = build_skills(manifests, SkillContext(config, own_files), package="vulcan.skills")
    tool_list = [t for s in skills for t in s.tools]
    tools = {t.name: t.execute for t in tool_list}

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
    context_pipeline.register_provider(
        AvailableCapabilitiesProvider(registry, lambda cap: permissions.check(cap) is None)
    )
    context_pipeline.register_provider(ActiveTaskProvider(session_manager))
    context_pipeline.register_provider(IdentityContextProvider(identity_provider))
    context_pipeline.register_provider(MemoryContextProvider(memory_manager))
    context_pipeline.register_provider(ConversationSummaryProvider(memory_manager.summarizer))

    knowledge_vault = _open_knowledge_vault(config, chroma_service)
    if knowledge_vault is not None:
        # Indexing runs on its own thread so startup isn't blocked; replies use what's indexed.
        knowledge_vault.start_indexing()
        context_pipeline.register_provider(VaultKnowledgeProvider(knowledge_vault))

    # Workflows share Vulcan's database; their steps run through the command bus (and so
    # through the permission gate and approvals, set up below).
    # Agent personas for "delegate: <goal>" (Phase 6). Their own model calls happen only on
    # the workflow thread, after the chat reply in progress (see AgentAsker).
    personas = load_personas()
    persona_notes = PersonaNotes(Path(config.app.workspace_dir) / NOTES_FILE)
    asker = AgentAsker(
        inference_provider,
        config.model.default_model,
        personas,
        think=False if config.model.disable_thinking else None,
        lessons=persona_notes.for_persona,
    )
    workflow_store = WorkflowStore(config.sqlite.db_path, config.sqlite.timeout_seconds)
    workflows = WorkflowCoordinator(
        command_bus,
        workflow_store,
        event_bus,
        ask=asker,
        workspace_dir=config.app.workspace_dir,
    )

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
        temperature=config.model.temperature,
        # The model may pick tools of enabled skills; running one still goes through the gate.
        tools=lambda: [t for t in tool_list if permissions.check(t.name) is None],
        workflows=workflows,
        personas=personas,
    )
    # A turn that crashed before finishing must not stop agents for good: wait at most 5 min.
    asker.wait_for_chat = lambda: router.idle.wait(timeout=300)
    router.summary_when_idle = load_chat_settings(config.app.workspace_dir)["summary_when_idle"]
    if isinstance(inference_provider, OllamaProvider):
        # Memory work stops for a reply instead of holding it up (Ollama runs one at a time).
        inference_provider.chat_waiting = lambda: not router.idle.is_set()

    # Milestones (capabilities run or refused, memories saved) go to the Life Log.
    # Its own worker: on the router's, entries waited behind memory extraction (a model call of
    # up to a minute on a CPU) and got that much later in the Activity module.
    life_log_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="life-log")
    life_log = LifeLogRecorder(
        event_bus, memory_manager.get_life_log_memory(), life_log_worker.submit
    )

    # Folder watching (Phase 9): off unless VULCAN_WATCH_FOLDERS names folders. Vulcan's own
    # files are ignored: its database changes with every Life Log entry.
    folder_watch = None
    watched = parse_folders(config.watch.folders)
    if watched:
        folder_watch = FolderWatcher(
            watched,
            lambda folder, changes: life_log.record(
                "files",
                f"Files changed in {folder.name}",
                "ok",
                changes.summary(),
                metadata={"folder": str(folder)},
            ),
            ignored=own_files + [config.app.workspace_dir, config.obsidian.vault_path],
            interval_seconds=config.watch.interval_seconds,
        )
        folder_watch.start()
        # Replies about files see the latest changes (names only).
        context_pipeline.register_provider(FileChangesProvider(folder_watch))

    # Reflection (Phase 8): no model call; it only suggests, and the user applies.
    reflector = Reflector(
        memory_manager, workflow_store.load_recent, persona_notes, life_log.record
    )

    if warm_up:
        # First, so the first reply is quick: the model reads the system prompt now.
        router.run_in_background(router.warm_up, "Getting ready")
    # Drain the offline memory queue in the background so startup isn't blocked by model calls.
    router.run_in_background(memory_manager.council.process_pending_queue)

    # Setup core system command handlers
    approvals = ApprovalBroker(timeout_seconds=config.approvals.timeout_seconds)
    command_handler = SystemCommandHandler(
        command_bus, event_bus, permissions, tools, approver=approvals.request
    )
    command_handler.initialize_standard_handlers()

    # Reminders, timers and the morning brief: local, no model call. Its clock thread starts
    # here; what it shows reaches the HUD once the bridge sets its listener.
    # Weather (Open-Meteo, no key) is off until Settings > System > Weather location is set.
    weather = WeatherService(lambda: config.weather.location, lambda: config.weather.units)
    reminders = ReminderService(
        config.app.workspace_dir,
        BriefSources(
            workflows=workflows.snapshot,
            life_log=lambda limit: memory_manager.sqlite_repo.get_life_log(limit=limit),
            model_online=inference_provider.is_online,
            weather=weather.brief,
        ),
        brief_time=lambda: config.brief.time,
        record=life_log.record,
        weather=weather.answer,
    )
    router.reminders = reminders
    reminders.start()
    # Shopping, to-do and other lists: local, no model call.
    lists = ListService(config.app.workspace_dir)
    router.lists = lists

    return Core(
        container=container,
        config=config,
        registry=registry,
        inference_provider=inference_provider,
        memory_manager=memory_manager,
        router=router,
        permissions=permissions,
        life_log=life_log,
        life_log_worker=life_log_worker,
        approvals=approvals,
        workflows=workflows,
        reflector=reflector,
        knowledge_vault=knowledge_vault,
        folder_watch=folder_watch,
        reminders=reminders,
        lists=lists,
        tools=tool_list,
    )
