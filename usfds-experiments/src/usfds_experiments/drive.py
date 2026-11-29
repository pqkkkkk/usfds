"""Google Drive folder resolution & dataset/result sync for Colab VMs.

A Drive folder may be given as a URL, a bare folder ID, or a mounted filesystem path.
On a Colab VM with Drive mounted at `/content/drive`, a folder ID is resolved in this order:
1. Local JSON cache (`id -> path`, validated to still exist).
2. `/content/drive/.shortcut-targets-by-id/<ID>` (folders shared with you / added as shortcut).
3. Best-effort scan of `MyDrive` (depth <= 3) reading the `user.drive.id` xattr.
If none match, a clear error tells the user to add a shortcut or pass a mounted path.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
from typing import Callable, Dict, Optional

DEFAULT_DRIVE_ROOT = Path("/content/drive")
DEFAULT_CACHE_PATH = Path("/content/.usfds_drive_folder_cache.json")

_FOLDER_URL_RE = re.compile(r"/folders/([A-Za-z0-9_-]+)")
_BARE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{15,}$")
_MAX_SCAN_DEPTH = 3
_MAX_SCAN_DIRS = 5000

XattrReader = Callable[[Path], Optional[str]]


def parse_drive_folder_id(spec: str) -> Optional[str]:
	"""Return the Drive folder ID if `spec` is a Drive folder URL or a bare ID; None for filesystem paths."""
	text = str(spec).strip()
	if text.startswith(("http://", "https://")):
		match = _FOLDER_URL_RE.search(text)
		return match.group(1) if match else None
	if "/" not in text and "\\" not in text and _BARE_ID_RE.fullmatch(text):
		return text
	return None


def _default_xattr_reader(path: Path) -> Optional[str]:
	getter = getattr(os, "getxattr", None)  # Linux only
	if getter is None:
		return None
	try:
		return getter(str(path), "user.drive.id").decode("utf-8")
	except (OSError, UnicodeDecodeError):
		return None


def _load_cache(cache_path: Path) -> Dict[str, str]:
	try:
		data = json.loads(cache_path.read_text(encoding="utf-8"))
		return data if isinstance(data, dict) else {}
	except (OSError, ValueError):
		return {}


def _store_cache(cache_path: Path, cache: Dict[str, str]) -> None:
	try:
		cache_path.parent.mkdir(parents=True, exist_ok=True)
		cache_path.write_text(json.dumps(cache), encoding="utf-8")
	except OSError:
		pass


def _scan_for_folder_id(mydrive: Path, folder_id: str, xattr_reader: XattrReader) -> Optional[Path]:
	if not mydrive.is_dir():
		return None
	queue = [(mydrive, 0)]
	visited = 0
	while queue:
		current, depth = queue.pop(0)
		if depth >= _MAX_SCAN_DEPTH:
			continue
		try:
			children = sorted(p for p in current.iterdir() if p.is_dir() and not p.name.startswith("."))
		except OSError:
			continue
		for child in children:
			visited += 1
			if visited > _MAX_SCAN_DIRS:
				return None
			if xattr_reader(child) == folder_id:
				return child
			queue.append((child, depth + 1))
	return None


def resolve_drive_folder_spec(
	spec: str,
	drive_root: Path = DEFAULT_DRIVE_ROOT,
	cache_path: Path = DEFAULT_CACHE_PATH,
	xattr_reader: XattrReader = _default_xattr_reader,
) -> Path:
	"""Resolve a Drive folder URL / ID / path to a directory on the mounted Drive filesystem."""
	folder_id = parse_drive_folder_id(spec)
	if folder_id is None:
		return Path(spec)

	cache = _load_cache(cache_path)
	cached = cache.get(folder_id)
	if cached and Path(cached).is_dir():
		return Path(cached)

	found: Optional[Path] = None
	shortcut = drive_root / ".shortcut-targets-by-id" / folder_id
	if shortcut.is_dir():
		found = shortcut
	else:
		found = _scan_for_folder_id(drive_root / "MyDrive", folder_id, xattr_reader)

	if found is None:
		raise FileNotFoundError(
			f"Cannot locate Drive folder ID '{folder_id}' under '{drive_root}'. "
			"Mount Drive first and either add the folder to 'My Drive' as a shortcut "
			"(Drive web: right click > Organize > Add shortcut) or set CCFD_DRIVE_DATA_DIR / "
			"CCFD_DRIVE_SYNC_DIR to a mounted path such as /content/drive/MyDrive/<folder>."
		)

	cache[folder_id] = str(found)
	_store_cache(cache_path, cache)
	return found


def sync_dataset_from_drive(
	raw_rel_path: str,
	local_data_dir: Path,
	drive_data_dir: Path,
	dataset_name: str,
) -> Path:
	"""Copy one dataset file from the Drive dataset folder to the local SSD (Drive FUSE I/O is slow)."""
	rel = Path(raw_rel_path)
	if rel.is_absolute():
		raise ValueError(f"Dataset path for '{dataset_name}' must be relative to the dataset folder: {rel}")

	source = drive_data_dir / rel
	if not source.is_file():
		candidates = sorted(drive_data_dir.rglob(rel.name)) if drive_data_dir.is_dir() else []
		if len(candidates) == 1:
			source = candidates[0]
		else:
			raise FileNotFoundError(
				f"Dataset '{dataset_name}' not found in Drive folder '{drive_data_dir}' "
				f"(looked for '{rel}'; {len(candidates)} basename matches)."
			)

	dest = local_data_dir / rel
	dest.parent.mkdir(parents=True, exist_ok=True)
	tmp = dest.with_suffix(dest.suffix + ".tmp")
	shutil.copy2(source, tmp)
	os.replace(tmp, dest)
	return dest


def restore_run_from_drive(drive_run_dir: Path, run_dir: Path) -> bool:
	"""Copy a previously mirrored run (metrics.json etc.) from Drive to the local run dir."""
	if not (drive_run_dir / "metrics.json").is_file():
		return False
	run_dir.mkdir(parents=True, exist_ok=True)
	for name in ("metrics.json", "config_resolved.yaml", "val_probs.npy", "test_probs.npy"):
		src = drive_run_dir / name
		if src.is_file():
			shutil.copy2(src, run_dir / name)
	return True
