import shutil
from pathlib import Path
from typing import Iterable


class UnsafeDeletionPathError(RuntimeError):
    pass


def _ensure_owned_path(path: Path, roots: Iterable[Path]) -> Path:
    resolved = path.resolve()
    for root in roots:
        try:
            resolved.relative_to(root.resolve())
            return resolved
        except ValueError:
            continue
    raise UnsafeDeletionPathError(f"Refusing to delete path outside app ownership: {path}")


def delete_browser_profile(profile_dir: Path, project_dir: Path) -> int:
    target = _ensure_owned_path(
        profile_dir,
        [project_dir / "browser_data"],
    )
    if not target.exists():
        return 0
    count = sum(1 for _ in target.rglob("*"))
    shutil.rmtree(target)
    return count


def clear_candidate_profile(profile_path: Path, project_dir: Path) -> bool:
    target = _ensure_owned_path(profile_path, [project_dir])
    if not target.is_file() or target.name != "profile.py":
        raise UnsafeDeletionPathError("Candidate profile is not the application profile.py")
    target.write_text("CANDIDATE_PROFILE = {}\n", encoding="utf-8")
    return True
