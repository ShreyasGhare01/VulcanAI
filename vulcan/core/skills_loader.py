"""Auto-discovery dynamic skills loader scanning folders for manifest.json with constructor injection."""

import json
import os
from pathlib import Path

from pydantic import ValidationError

from vulcan.core.models import Capability, SkillManifest
from vulcan.core.registry import ICapabilityRegistry
from vulcan.utils.logging import get_logger

# vulcan/skills, wherever Vulcan is started from.
SKILLS_DIR = str(Path(__file__).resolve().parents[1] / "skills")


class SkillLoader:
    """Discovers and registers local skills based on workspace folder scanning."""

    def __init__(self, registry: ICapabilityRegistry, skills_dir: str = SKILLS_DIR):
        self.registry = registry
        self.skills_dir = skills_dir
        self.logger = get_logger("skill_loader")

    def discover_and_register_all(self) -> list[SkillManifest]:
        """Scans skills directory, parses/validates manifest schemas, and registers capabilities."""
        discovered: list[SkillManifest] = []
        if not os.path.exists(self.skills_dir):
            self.logger.warning(f"Skills directory '{self.skills_dir}' does not exist.")
            return discovered

        names: set[str] = set()
        for entry in sorted(os.listdir(self.skills_dir)):
            subpath = os.path.join(self.skills_dir, entry)
            if os.path.isdir(subpath):
                manifest_path = os.path.join(subpath, "manifest.json")
                if os.path.exists(manifest_path):
                    try:
                        with open(manifest_path, encoding="utf-8") as f:
                            raw_data = json.load(f)

                        # Validate manifest schema cleanly using Pydantic
                        manifest = SkillManifest.model_validate(raw_data)

                        # The toolbox and toolbox.json identify a skill by name, so it must
                        # be unique and match its folder.
                        if manifest.name != entry:
                            self.logger.error(
                                f"Skill manifest at {manifest_path} is named '{manifest.name}' "
                                f"but its folder is '{entry}'. Skipped."
                            )
                            continue
                        if manifest.name in names:
                            self.logger.error(f"Duplicate skill name '{manifest.name}'. Skipped.")
                            continue
                        if not manifest.exposed_capabilities:
                            self.logger.error(
                                f"Skill '{manifest.name}' exposes no capabilities. Skipped."
                            )
                            continue
                        names.add(manifest.name)

                        self.logger.info(
                            f"Discovered skill pack '{manifest.name}' (v{manifest.version})"
                        )

                        # Map and register all declared capabilities
                        for cap_name in manifest.exposed_capabilities:
                            cap_model = Capability(
                                name=cap_name,
                                version=manifest.version,
                                description=manifest.description,
                                provider=manifest.name,
                                required_permissions=manifest.required_permissions,
                            )
                            self.registry.register_capability(cap_model)

                        discovered.append(manifest)
                    except ValidationError as ve:
                        self.logger.error(
                            f"Schema validation failed for skill manifest at {manifest_path}: {ve}"
                        )
                    except Exception as e:
                        self.logger.error(f"Error loading skill manifest at {manifest_path}: {e}")

        return discovered
