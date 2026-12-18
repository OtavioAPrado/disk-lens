"""DiskLens — Ultra-fast Windows file & folder size scanner."""

from __future__ import annotations

import ctypes
import os
import stat
import string
import threading
import time
from dataclasses import dataclass, field
from typing import Any

# Windows file attribute flag for symlinks / junctions / mount points
FILE_ATTRIBUTE_REPARSE_POINT = 0x0400

# Critical system prefixes that must never be flagged as junk or sent to Recycle Bin
PROTECTED_PREFIXES = (
    "\\windows",
    "\\program files",
    "\\program files (x86)",
    "\\programdata",
    "\\$recycle.bin",
    "\\system volume information",
)

JUNK_GROUP_LABELS: dict[str, str] = {
    "temp": "Arquivos Temporários",
    "cache": "Caches de Apps e Navegadores",
    "dumps_logs": "Logs e Relatórios de Erro",
    "dev_cache": "Caches de Desenvolvimento",
    "downloads_installers": "Instaladores Antigos (Downloads)",
}

_TEMP_EXTS = {".tmp", ".temp", ".bak", ".old"}
_DUMP_EXTS = {".dmp", ".mdmp", ".hdmp"}
_LOG_EXTS = {".log", ".etl"}
_INSTALLER_EXTS = {".exe", ".msi", ".msix", ".iso", ".zip", ".rar", ".7z", ".dmg"}
_TEMP_FILENAMES = {"thumbs.db", ".ds_store", "ehthumbs.db"}

_CACHE_DIR_MARKERS = (
    "\\cache\\",
    "\\cache2\\",
    "\\code cache\\",
    "\\gpucache\\",
    "\\shadercache\\",
    "\\dawncache\\",
    "\\crashpad\\",
    "\\service worker\\cachestorage\\",
    "\\inetcache\\",
    "\\pip\\cache\\",
    "\\npm-cache\\",
    "\\uv-cache\\",
    "\\nuget\\v3-cache\\",
)

_DEV_CACHE_MARKERS = (
    "\\__pycache__\\",
    "\\.pytest_cache\\",
    "\\.mypy_cache\\",
    "\\.ruff_cache\\",
    "\\.next\\cache\\",
    "\\.vite\\",
)


def is_protected_path(path: str) -> bool:
    """Return True if path points inside critical Windows OS directories or drive roots."""
    norm = os.path.normpath(path)
    _, tail = os.path.splitdrive(norm)
    low_tail = tail.lower()
    if not low_tail or low_tail == "\\":
        return True
    for prefix in PROTECTED_PREFIXES:
        if low_tail == prefix or low_tail.startswith(prefix + "\\"):
            return True
    return False


def _dir_junk_context(dir_path: str) -> str:
    """Classify a directory path once for fast unnecessary-file matching."""
    if is_protected_path(dir_path):
        return "protected"
    padded = dir_path.lower().rstrip("\\/") + "\\"
    if "\\appdata\\local\\temp\\" in padded or "\\temp\\" in padded or "\\tmp\\" in padded:
        return "temp"
    if "\\crashdumps\\" in padded or "\\minidump\\" in padded:
        return "crash"
    for marker in _DEV_CACHE_MARKERS:
        if marker in padded:
            return "dev_cache"
    for marker in _CACHE_DIR_MARKERS:
        if marker in padded:
            return "cache"
    if "\\downloads\\" in padded:
        return "downloads"
    return ""


def classify_junk_record(
    dir_context: str,
    name: str,
    ext: str,
    size: int,
    mtime: float,
    now_epoch: float,
) -> tuple[str, str, str] | None:
    """Return (group, safety, reason) if a file is unnecessary/reviewable, else None.

    safety is either 'safe' (Seguro remover) or 'review' (Revisar antes).
    """
    if dir_context == "protected":
        return None

    low_name = name.lower()
    if low_name in _TEMP_FILENAMES:
        return ("temp", "safe", "Arquivo de miniatura/sistema temporário")

    if dir_context == "temp":
        return ("temp", "safe", "Arquivo em pasta de arquivos temporários (Temp)")

    if ext in _TEMP_EXTS:
        return ("temp", "safe", f"Arquivo temporário ou backup ({ext})")

    if dir_context == "dev_cache" or ext in (".pyc", ".pyo"):
        return ("dev_cache", "safe", "Cache compilado de desenvolvimento (recriado automaticamente)")

    if dir_context == "cache" or ext == ".cache":
        return ("cache", "safe", "Cache temporário de aplicativo ou navegador")

    if dir_context == "crash" or ext in _DUMP_EXTS:
        return ("dumps_logs", "safe", "Arquivo de despejo de falha (Crash Dump)")

    if ext in _LOG_EXTS and size >= 512 * 1024:
        return ("dumps_logs", "safe", "Arquivo de log grande (≥ 512 KB)")

    if dir_context == "downloads" and ext in _INSTALLER_EXTS:
        age_days = (now_epoch - mtime) / 86400.0
        if age_days >= 14.0 or size >= 25 * 1024 * 1024:
            return (
                "downloads_installers",
                "review",
                "Instalador ou pacote em Downloads — verifique se ainda precisa",
            )

    return None

CATEGORY_LABELS: dict[str, str] = {
    "video": "Vídeos",
    "archive": "Compactados & Imagens ISO",
    "app": "Programas & Executáveis",
    "image": "Imagens & Design",
    "audio": "Áudios & Músicas",
    "document": "Documentos & PDFs",
    "code": "Código & Dados",
    "system": "Sistema & Logs",
    "other": "Outros",
}

EXTENSION_CATEGORIES: dict[str, str] = {}

_CATEGORY_EXTS: dict[str, tuple[str, ...]] = {
    "video": (
        ".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".webm", ".m4v",
        ".mpeg", ".mpg", ".3gp", ".ts", ".vob",
    ),
    "archive": (
        ".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".zst",
        ".iso", ".img", ".vhd", ".vhdx", ".vmdk", ".cab", ".dmg",
    ),
    "app": (
        ".exe", ".msi", ".msix", ".appx", ".dll", ".sys", ".pak", ".bin",
        ".apk", ".bat", ".cmd", ".ps1", ".jar", ".whl",
    ),
    "image": (
        ".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".tiff", ".tif",
        ".svg", ".ico", ".heic", ".raw", ".cr2", ".nef", ".psd", ".ai",
        ".fig", ".blend", ".fbx", ".obj",
    ),
    "audio": (
        ".mp3", ".wav", ".flac", ".aac", ".ogg", ".wma", ".m4a", ".opus",
        ".aiff", ".mid", ".midi",
    ),
    "document": (
        ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".odt",
        ".ods", ".odp", ".txt", ".rtf", ".epub", ".mobi", ".md", ".csv",
    ),
    "code": (
        ".py", ".js", ".ts", ".tsx", ".jsx", ".html", ".css", ".scss",
        ".json", ".xml", ".yaml", ".yml", ".toml", ".sql", ".db", ".sqlite",
        ".sqlite3", ".parquet", ".c", ".cpp", ".h", ".hpp", ".cs", ".java",
        ".go", ".rs", ".php", ".rb", ".ipynb", ".lock",
    ),
    "system": (
        ".log", ".tmp", ".temp", ".dmp", ".bak", ".old", ".cache", ".etl",
        ".evtx", ".dat", ".ini", ".cfg", ".reg",
    ),
}

for _cat, _exts in _CATEGORY_EXTS.items():
    for _ext in _exts:
        EXTENSION_CATEGORIES[_ext] = _cat


def classify_extension(ext: str) -> str:
    """Return the category key for a lowercase file extension."""
    return EXTENSION_CATEGORIES.get(ext, "other")


def get_windows_drives() -> list[dict[str, Any]]:
    """Return mounted drives with total, used, and free space plus volume label."""
    drives: list[dict[str, Any]] = []
    bitmask = 0
    if os.name == "nt":
        try:
            bitmask = ctypes.windll.kernel32.GetLogicalDrives()
        except Exception:
            bitmask = 0

    candidates: list[str] = []
    if bitmask:
        for idx, letter in enumerate(string.ascii_uppercase):
            if bitmask & (1 << idx):
                candidates.append(f"{letter}:\\")
    elif os.name == "nt":
        for letter in string.ascii_uppercase:
            root = f"{letter}:\\"
            if os.path.exists(root):
                candidates.append(root)
    else:
        candidates.append("/")

    for root in candidates:
        try:
            usage = os.statvfs(root) if hasattr(os, "statvfs") else None
            if os.name == "nt":
                total_bytes = ctypes.c_ulonglong(0)
                free_bytes = ctypes.c_ulonglong(0)
                avail_bytes = ctypes.c_ulonglong(0)
                ok = ctypes.windll.kernel32.GetDiskFreeSpaceExW(
                    ctypes.c_wchar_p(root),
                    ctypes.byref(avail_bytes),
                    ctypes.byref(total_bytes),
                    ctypes.byref(free_bytes),
                )
                if not ok:
                    continue
                total = total_bytes.value
                free = free_bytes.value
                used = max(0, total - free)

                label_buf = ctypes.create_unicode_buffer(261)
                fs_buf = ctypes.create_unicode_buffer(261)
                ctypes.windll.kernel32.GetVolumeInformationW(
                    ctypes.c_wchar_p(root),
                    label_buf,
                    261,
                    None,
                    None,
                    None,
                    fs_buf,
                    261,
                )
                drive_type = ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(root))
                # 2 = removable, 3 = fixed, 4 = network, 5 = cdrom, 6 = ramdisk
                if drive_type == 5 and total == 0:
                    continue
                label = label_buf.value or ("Disco Local" if drive_type == 3 else "Unidade")
                fs_name = fs_buf.value or ""
            else:
                assert usage is not None
                total = usage.f_frsize * usage.f_blocks
                free = usage.f_frsize * usage.f_bavail
                used = max(0, total - free)
                label = "Sistema"
                fs_name = ""

            drives.append(
                {
                    "path": root,
                    "label": label,
                    "filesystem": fs_name,
                    "total_bytes": total,
                    "used_bytes": used,
                    "free_bytes": free,
                    "used_percent": round((used / total) * 100, 1) if total else 0.0,
                }
            )
        except OSError:
            continue

    return drives


def get_quick_folders() -> list[dict[str, str]]:
    """Return common user directories that actually exist on disk."""
    home = os.path.expanduser("~")
    candidates = [
        ("Pasta do Usuário", home),
        ("Downloads", os.path.join(home, "Downloads")),
        ("Documentos", os.path.join(home, "Documents")),
        ("Área de Trabalho", os.path.join(home, "Desktop")),
        ("Vídeos", os.path.join(home, "Videos")),
        ("Imagens", os.path.join(home, "Pictures")),
        ("AppData", os.path.join(home, "AppData")),
    ]
    seen: set[str] = set()
    result: list[dict[str, str]] = []
    for label, path in candidates:
        norm = os.path.normpath(path)
        if norm not in seen and os.path.isdir(norm):
            seen.add(norm)
            result.append({"label": label, "path": norm})
    return result


def _is_reparse_or_symlink(entry: os.DirEntry[str], st: os.stat_result | None = None) -> bool:
    """Detect symlinks and Windows junctions/reparse points to avoid loops & double counting."""
    try:
        if entry.is_symlink():
            return True
    except OSError:
        return True

    if os.name == "nt":
        try:
            attrs = getattr(st, "st_file_attributes", None)
            if attrs is None:
                attrs = entry.stat(follow_symlinks=False).st_file_attributes
            if attrs & FILE_ATTRIBUTE_REPARSE_POINT:
                return True
        except OSError:
            return True
    return False


@dataclass
class ScanIndex:
    """Compact in-memory index of scanned files and folder sizes."""

    targets: list[str] = field(default_factory=list)
    # Compact file records: (size_bytes, mtime_epoch, ext_str, category_str, dir_idx, name)
    files_by_size_desc: list[tuple[int, float, str, str, int, str]] = field(default_factory=list)
    dirs: list[str] = field(default_factory=list)
    # Folder stats indexed by dir_idx
    dir_direct_size: list[int] = field(default_factory=list)
    dir_total_size: list[int] = field(default_factory=list)
    dir_file_count: list[int] = field(default_factory=list)
    dir_total_files: list[int] = field(default_factory=list)
    dir_children: dict[int, list[int]] = field(default_factory=dict)
    dir_parent: list[int] = field(default_factory=list)
    dir_path_to_idx: dict[str, int] = field(default_factory=dict)
    root_dir_indices: list[int] = field(default_factory=list)

    category_stats: dict[str, dict[str, int]] = field(default_factory=dict)
    ext_stats: list[dict[str, Any]] = field(default_factory=list)
    # Junk items sorted heaviest to lightest:
    # (size_bytes, mtime_epoch, ext_str, group_key, safety, reason, dir_idx, name)
    junk_by_size_desc: list[tuple[int, float, str, str, str, str, int, str]] = field(
        default_factory=list
    )
    junk_group_stats: dict[str, dict[str, int]] = field(default_factory=dict)
    total_junk_bytes: int = 0
    total_junk_files: int = 0
    safe_junk_bytes: int = 0
    safe_junk_files: int = 0
    total_bytes: int = 0
    total_files: int = 0
    total_dirs: int = 0
    errors_count: int = 0
    duration_seconds: float = 0.0


class DiskScanner:
    """Thread-safe background scanner that indexes files and computes folder totals."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cancel_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._status = "idle"  # idle | scanning | sorting | completed | cancelled | error
        self._error_message = ""
        self._progress: dict[str, Any] = {
            "files_scanned": 0,
            "dirs_scanned": 0,
            "bytes_scanned": 0,
            "estimated_total_bytes": 0,
            "progress_percent": 0.0,
            "errors_count": 0,
            "current_path": "",
            "started_at": 0.0,
            "elapsed_seconds": 0.0,
            "targets": [],
        }
        self._index: ScanIndex | None = None

    def start_scan(self, targets: list[str]) -> tuple[bool, str]:
        """Start a new scan in a background thread."""
        clean_targets: list[str] = []
        seen: set[str] = set()
        for raw in targets:
            norm = os.path.normpath(raw.strip())
            if not norm:
                continue
            # Keep trailing backslash for drive roots like C:\
            if len(norm) == 2 and norm[1] == ":":
                norm += "\\"
            if os.path.exists(norm) and norm.lower() not in seen:
                seen.add(norm.lower())
                clean_targets.append(norm)

        if not clean_targets:
            return False, "Nenhum caminho válido selecionado para escanear."

        with self._lock:
            if self._status in ("scanning", "sorting"):
                return False, "Já existe um escaneamento em andamento."
            self._cancel_event.clear()
            self._status = "scanning"
            self._error_message = ""
            self._progress = {
                "files_scanned": 0,
                "dirs_scanned": 0,
                "bytes_scanned": 0,
                "estimated_total_bytes": 0,
                "progress_percent": 0.0,
                "errors_count": 0,
                "current_path": clean_targets[0],
                "started_at": time.time(),
                "elapsed_seconds": 0.0,
                "targets": clean_targets,
            }
            self._thread = threading.Thread(
                target=self._run_scan,
                args=(clean_targets,),
                daemon=True,
                name="DiskLensScanner",
            )
            self._thread.start()
        return True, "Escaneamento iniciado."

    def cancel_scan(self) -> bool:
        """Request cancellation of the active scan."""
        with self._lock:
            if self._status not in ("scanning", "sorting"):
                return False
            self._cancel_event.set()
            return True

    def get_status(self) -> dict[str, Any]:
        """Return live progress and summary stats when available."""
        with self._lock:
            status = self._status
            error_msg = self._error_message
            progress = dict(self._progress)
            if status in ("scanning", "sorting") and progress["started_at"]:
                progress["elapsed_seconds"] = round(time.time() - progress["started_at"], 2)
            idx = self._index

        summary: dict[str, Any] | None = None
        if idx is not None and status == "completed":
            largest_file = None
            if idx.files_by_size_desc:
                size, mtime, ext, cat, dir_idx, name = idx.files_by_size_desc[0]
                dir_path = idx.dirs[dir_idx]
                largest_file = {
                    "name": name,
                    "path": os.path.join(dir_path, name),
                    "dir": dir_path,
                    "size_bytes": size,
                    "mtime": mtime,
                    "ext": ext,
                    "category": cat,
                    "category_label": CATEGORY_LABELS.get(cat, "Outros"),
                }

            categories_out = []
            for cat_key, cat_label in CATEGORY_LABELS.items():
                stats = idx.category_stats.get(cat_key, {"bytes": 0, "count": 0})
                categories_out.append(
                    {
                        "key": cat_key,
                        "label": cat_label,
                        "bytes": stats["bytes"],
                        "count": stats["count"],
                        "percent": round((stats["bytes"] / idx.total_bytes) * 100, 2)
                        if idx.total_bytes
                        else 0.0,
                    }
                )
            categories_out.sort(key=lambda item: item["bytes"], reverse=True)

            junk_groups_out = []
            for grp_key, grp_label in JUNK_GROUP_LABELS.items():
                grp_stats = idx.junk_group_stats.get(grp_key, {"bytes": 0, "count": 0})
                junk_groups_out.append(
                    {
                        "key": grp_key,
                        "label": grp_label,
                        "bytes": grp_stats["bytes"],
                        "count": grp_stats["count"],
                    }
                )
            junk_groups_out.sort(key=lambda item: item["bytes"], reverse=True)

            summary = {
                "targets": idx.targets,
                "total_bytes": idx.total_bytes,
                "total_files": idx.total_files,
                "total_dirs": idx.total_dirs,
                "errors_count": idx.errors_count,
                "duration_seconds": idx.duration_seconds,
                "largest_file": largest_file,
                "categories": categories_out,
                "top_extensions": idx.ext_stats[:20],
                "junk_summary": {
                    "total_bytes": idx.total_junk_bytes,
                    "total_files": idx.total_junk_files,
                    "safe_bytes": idx.safe_junk_bytes,
                    "safe_files": idx.safe_junk_files,
                    "groups": junk_groups_out,
                },
                "roots": [
                    {
                        "dir_idx": r_idx,
                        "path": idx.dirs[r_idx],
                        "total_bytes": idx.dir_total_size[r_idx],
                        "total_files": idx.dir_total_files[r_idx],
                    }
                    for r_idx in idx.root_dir_indices
                ],
            }

        return {
            "status": status,
            "error": error_msg,
            "progress": progress,
            "summary": summary,
        }

    def query_files(
        self,
        *,
        offset: int = 0,
        limit: int = 100,
        search: str = "",
        category: str = "",
        ext: str = "",
        drive: str = "",
        min_size: int = 0,
        sort_by: str = "size_desc",
    ) -> dict[str, Any]:
        """Filter, sort, and paginate scanned files."""
        with self._lock:
            idx = self._index
        if idx is None:
            return {"total_matched": 0, "total_bytes_matched": 0, "max_item_bytes": 0, "items": []}

        q = search.strip().lower()
        cat_filter = category.strip().lower()
        ext_filter = ext.strip().lower()
        if ext_filter and not ext_filter.startswith("."):
            ext_filter = f".{ext_filter}"
        drive_filter = drive.strip().lower()

        # Precompute matching dir indices if drive or path search is active
        dir_match_mask: list[bool] | None = None
        if drive_filter:
            dir_match_mask = [d.lower().startswith(drive_filter) for d in idx.dirs]

        records = idx.files_by_size_desc
        has_filters = bool(q or cat_filter or ext_filter or drive_filter or min_size > 0)

        if not has_filters and sort_by == "size_desc":
            total_matched = len(records)
            total_bytes_matched = idx.total_bytes
            max_item_bytes = records[0][0] if records else 0
            page = records[offset : offset + limit]
        else:
            matched: list[tuple[int, float, str, str, int, str]] = []
            total_bytes_matched = 0
            for rec in records:
                size, mtime, r_ext, r_cat, dir_idx, name = rec
                if min_size > 0 and size < min_size:
                    # files_by_size_desc is sorted descending by size; early exit!
                    break
                if cat_filter and r_cat != cat_filter:
                    continue
                if ext_filter and r_ext != ext_filter:
                    continue
                if dir_match_mask is not None and not dir_match_mask[dir_idx]:
                    continue
                if q:
                    if q not in name.lower() and q not in idx.dirs[dir_idx].lower():
                        continue
                matched.append(rec)
                total_bytes_matched += size

            if sort_by == "size_asc":
                matched.reverse()
            elif sort_by == "name_asc":
                matched.sort(key=lambda r: r[5].lower())
            elif sort_by == "mtime_desc":
                matched.sort(key=lambda r: r[1], reverse=True)

            total_matched = len(matched)
            max_item_bytes = max((r[0] for r in matched), default=0) if sort_by != "size_desc" else (
                matched[0][0] if matched else 0
            )
            page = matched[offset : offset + limit]

        items = []
        for pos, (size, mtime, r_ext, r_cat, dir_idx, name) in enumerate(page, start=offset + 1):
            dir_path = idx.dirs[dir_idx]
            items.append(
                {
                    "rank": pos,
                    "name": name,
                    "dir": dir_path,
                    "path": os.path.join(dir_path, name),
                    "size_bytes": size,
                    "mtime": mtime,
                    "ext": r_ext,
                    "category": r_cat,
                    "category_label": CATEGORY_LABELS.get(r_cat, "Outros"),
                }
            )

        return {
            "total_matched": total_matched,
            "total_bytes_matched": total_bytes_matched,
            "max_item_bytes": max_item_bytes,
            "items": items,
        }

    def query_folders(self, path: str = "", limit: int = 100) -> dict[str, Any]:
        """Return subfolder sizes for a given directory path, or roots if path is empty."""
        with self._lock:
            idx = self._index
        if idx is None:
            return {"current_path": "", "parent_path": "", "breadcrumbs": [], "folders": [], "files": []}

        norm = os.path.normpath(path) if path else ""
        if len(norm) == 2 and norm[1] == ":":
            norm += "\\"

        if not norm:
            folders = []
            for r_idx in idx.root_dir_indices:
                folders.append(
                    {
                        "name": idx.dirs[r_idx],
                        "path": idx.dirs[r_idx],
                        "total_bytes": idx.dir_total_size[r_idx],
                        "direct_bytes": idx.dir_direct_size[r_idx],
                        "total_files": idx.dir_total_files[r_idx],
                        "direct_files": idx.dir_file_count[r_idx],
                    }
                )
            folders.sort(key=lambda f: f["total_bytes"], reverse=True)
            return {
                "current_path": "",
                "parent_path": "",
                "breadcrumbs": [],
                "total_bytes": idx.total_bytes,
                "folders": folders[:limit],
                "files": [],
            }

        dir_idx = idx.dir_path_to_idx.get(norm)
        if dir_idx is None:
            # Try case-insensitive lookup on Windows
            norm_lower = norm.lower()
            for candidate_path, candidate_idx in idx.dir_path_to_idx.items():
                if candidate_path.lower() == norm_lower:
                    dir_idx = candidate_idx
                    norm = candidate_path
                    break

        if dir_idx is None:
            return {"current_path": norm, "parent_path": "", "breadcrumbs": [], "folders": [], "files": []}

        parent_idx = idx.dir_parent[dir_idx]
        parent_path = idx.dirs[parent_idx] if parent_idx >= 0 else ""

        breadcrumbs: list[dict[str, str]] = []
        cursor = dir_idx
        while cursor >= 0:
            c_path = idx.dirs[cursor]
            c_name = os.path.basename(c_path.rstrip("\\/")) or c_path
            breadcrumbs.append({"name": c_name, "path": c_path})
            cursor = idx.dir_parent[cursor]
        breadcrumbs.reverse()

        child_indices = idx.dir_children.get(dir_idx, [])
        folders = []
        for c_idx in child_indices:
            c_path = idx.dirs[c_idx]
            folders.append(
                {
                    "name": os.path.basename(c_path.rstrip("\\/")) or c_path,
                    "path": c_path,
                    "total_bytes": idx.dir_total_size[c_idx],
                    "direct_bytes": idx.dir_direct_size[c_idx],
                    "total_files": idx.dir_total_files[c_idx],
                    "direct_files": idx.dir_file_count[c_idx],
                }
            )
        folders.sort(key=lambda f: f["total_bytes"], reverse=True)

        direct_files = []
        for size, mtime, ext, cat, f_dir_idx, name in idx.files_by_size_desc:
            if f_dir_idx == dir_idx:
                direct_files.append(
                    {
                        "name": name,
                        "path": os.path.join(norm, name),
                        "dir": norm,
                        "size_bytes": size,
                        "mtime": mtime,
                        "ext": ext,
                        "category": cat,
                        "category_label": CATEGORY_LABELS.get(cat, "Outros"),
                    }
                )
                if len(direct_files) >= limit:
                    break

        return {
            "current_path": norm,
            "parent_path": parent_path,
            "breadcrumbs": breadcrumbs,
            "total_bytes": idx.dir_total_size[dir_idx],
            "folders": folders[:limit],
            "files": direct_files,
        }

    def query_treemap(self, limit: int = 40) -> dict[str, Any]:
        """Return top heaviest files and top folders for visual treemap/bars."""
        with self._lock:
            idx = self._index
        if idx is None:
            return {"top_files": [], "top_folders": []}

        top_files = []
        for pos, (size, mtime, ext, cat, dir_idx, name) in enumerate(
            idx.files_by_size_desc[:limit], start=1
        ):
            dir_path = idx.dirs[dir_idx]
            top_files.append(
                {
                    "rank": pos,
                    "name": name,
                    "path": os.path.join(dir_path, name),
                    "dir": dir_path,
                    "size_bytes": size,
                    "category": cat,
                    "category_label": CATEGORY_LABELS.get(cat, "Outros"),
                }
            )

        # Find heavy leaf/mid-level folders (skipping roots when possible for insight)
        folder_candidates = []
        for d_idx, total_sz in enumerate(idx.dir_total_size):
            if total_sz <= 0:
                continue
            if idx.dir_parent[d_idx] == -1 and len(idx.dir_children.get(d_idx, [])) > 0:
                continue
            folder_candidates.append((total_sz, idx.dir_total_files[d_idx], idx.dirs[d_idx]))
        folder_candidates.sort(key=lambda x: x[0], reverse=True)

        top_folders = [
            {
                "name": os.path.basename(path.rstrip("\\/")) or path,
                "path": path,
                "size_bytes": sz,
                "file_count": cnt,
            }
            for sz, cnt, path in folder_candidates[:limit]
        ]

        return {"top_files": top_files, "top_folders": top_folders}

    def query_junk(
        self,
        *,
        offset: int = 0,
        limit: int = 100,
        group: str = "",
        safety: str = "",
        search: str = "",
        min_size: int = 0,
    ) -> dict[str, Any]:
        """Filter and paginate unnecessary/cleanup-candidate files sorted heaviest to lightest."""
        with self._lock:
            idx = self._index
        if idx is None:
            return {
                "total_matched": 0,
                "total_bytes_matched": 0,
                "max_item_bytes": 0,
                "items": [],
            }

        grp_filter = group.strip().lower()
        safety_filter = safety.strip().lower()
        q = search.strip().lower()
        records = idx.junk_by_size_desc
        has_filters = bool(grp_filter or safety_filter or q or min_size > 0)

        if not has_filters:
            total_matched = len(records)
            total_bytes_matched = idx.total_junk_bytes
            max_item_bytes = records[0][0] if records else 0
            page = records[offset : offset + limit]
        else:
            matched: list[tuple[int, float, str, str, str, str, int, str]] = []
            total_bytes_matched = 0
            for rec in records:
                size, mtime, r_ext, r_grp, r_safety, r_reason, dir_idx, name = rec
                if min_size > 0 and size < min_size:
                    break
                if grp_filter and r_grp != grp_filter:
                    continue
                if safety_filter and r_safety != safety_filter:
                    continue
                if q and q not in name.lower() and q not in idx.dirs[dir_idx].lower():
                    continue
                matched.append(rec)
                total_bytes_matched += size

            total_matched = len(matched)
            max_item_bytes = matched[0][0] if matched else 0
            page = matched[offset : offset + limit]

        items = []
        for pos, (size, mtime, r_ext, r_grp, r_safety, r_reason, dir_idx, name) in enumerate(
            page, start=offset + 1
        ):
            dir_path = idx.dirs[dir_idx]
            items.append(
                {
                    "rank": pos,
                    "name": name,
                    "dir": dir_path,
                    "path": os.path.join(dir_path, name),
                    "size_bytes": size,
                    "mtime": mtime,
                    "ext": r_ext,
                    "group": r_grp,
                    "group_label": JUNK_GROUP_LABELS.get(r_grp, "Outros"),
                    "safety": r_safety,
                    "reason": r_reason,
                }
            )

        return {
            "total_matched": total_matched,
            "total_bytes_matched": total_bytes_matched,
            "max_item_bytes": max_item_bytes,
            "items": items,
        }

    def get_safe_junk_paths(self, group: str = "", limit: int = 500) -> list[str]:
        """Return file paths of 'safe' unnecessary files for quick batch selection."""
        with self._lock:
            idx = self._index
        if idx is None:
            return []
        grp_filter = group.strip().lower()
        paths: list[str] = []
        for size, mtime, r_ext, r_grp, r_safety, r_reason, dir_idx, name in idx.junk_by_size_desc:
            if r_safety != "safe":
                continue
            if grp_filter and r_grp != grp_filter:
                continue
            paths.append(os.path.join(idx.dirs[dir_idx], name))
            if len(paths) >= limit:
                break
        return paths

    def remove_file_from_index(self, file_path: str) -> None:
        """Update in-memory index after a file is moved to the Recycle Bin."""
        norm = os.path.normpath(file_path)
        target_dir = os.path.dirname(norm)
        target_name = os.path.basename(norm)

        with self._lock:
            idx = self._index
            if idx is None:
                return
            dir_idx = idx.dir_path_to_idx.get(target_dir)
            if dir_idx is None:
                low = target_dir.lower()
                for d_path, d_idx in idx.dir_path_to_idx.items():
                    if d_path.lower() == low:
                        dir_idx = d_idx
                        break
            if dir_idx is None:
                return

            removed_size = 0
            removed_cat = ""
            for pos, rec in enumerate(idx.files_by_size_desc):
                if rec[4] == dir_idx and rec[5].lower() == target_name.lower():
                    removed_size = rec[0]
                    removed_cat = rec[3]
                    idx.files_by_size_desc.pop(pos)
                    break

            if removed_size == 0 and not removed_cat:
                return

            idx.total_files = max(0, idx.total_files - 1)
            idx.total_bytes = max(0, idx.total_bytes - removed_size)
            if removed_cat in idx.category_stats:
                idx.category_stats[removed_cat]["bytes"] = max(
                    0, idx.category_stats[removed_cat]["bytes"] - removed_size
                )
                idx.category_stats[removed_cat]["count"] = max(
                    0, idx.category_stats[removed_cat]["count"] - 1
                )

            idx.dir_direct_size[dir_idx] = max(0, idx.dir_direct_size[dir_idx] - removed_size)
            idx.dir_file_count[dir_idx] = max(0, idx.dir_file_count[dir_idx] - 1)

            cursor = dir_idx
            while cursor >= 0:
                idx.dir_total_size[cursor] = max(0, idx.dir_total_size[cursor] - removed_size)
                idx.dir_total_files[cursor] = max(0, idx.dir_total_files[cursor] - 1)
                cursor = idx.dir_parent[cursor]

            for jpos, jrec in enumerate(idx.junk_by_size_desc):
                if jrec[6] == dir_idx and jrec[7].lower() == target_name.lower():
                    j_size, _, _, j_grp, j_safety, _, _, _ = jrec
                    idx.junk_by_size_desc.pop(jpos)
                    idx.total_junk_files = max(0, idx.total_junk_files - 1)
                    idx.total_junk_bytes = max(0, idx.total_junk_bytes - j_size)
                    if j_safety == "safe":
                        idx.safe_junk_files = max(0, idx.safe_junk_files - 1)
                        idx.safe_junk_bytes = max(0, idx.safe_junk_bytes - j_size)
                    if j_grp in idx.junk_group_stats:
                        idx.junk_group_stats[j_grp]["bytes"] = max(
                            0, idx.junk_group_stats[j_grp]["bytes"] - j_size
                        )
                        idx.junk_group_stats[j_grp]["count"] = max(
                            0, idx.junk_group_stats[j_grp]["count"] - 1
                        )
                    break

    def _run_scan(self, targets: list[str]) -> None:
        started_at = self._progress["started_at"]
        index = ScanIndex(targets=targets)
        records: list[tuple[int, float, str, str, int, str]] = []
        ext_agg: dict[str, list[int]] = {}
        cat_agg: dict[str, dict[str, int]] = {
            k: {"bytes": 0, "count": 0} for k in CATEGORY_LABELS
        }

        files_count = 0
        dirs_count = 0
        total_bytes = 0
        errors_count = 0
        last_progress_update = time.monotonic()

        # Estimate total bytes when scanning whole drives for accurate progress percentage
        estimated_total_bytes = 0
        all_drive_roots = all(
            os.path.splitdrive(t)[0] != "" and os.path.splitdrive(t)[1] in ("\\", "/")
            for t in targets
        )
        if all_drive_roots:
            drive_map = {d["path"].lower(): d["used_bytes"] for d in get_windows_drives()}
            estimated_total_bytes = sum(drive_map.get(t.lower(), 0) for t in targets)

        completed_weight = 0.0
        max_pct_seen = 0.0

        def compute_progress_pct(scanned_bytes: int, tree_fraction: float) -> float:
            nonlocal max_pct_seen
            if estimated_total_bytes > 0:
                byte_frac = min(1.0, scanned_bytes / estimated_total_bytes)
                raw_pct = (0.75 * byte_frac + 0.25 * tree_fraction) * 98.0
            else:
                raw_pct = tree_fraction * 98.0
            clamped = min(98.0, max(max_pct_seen, round(raw_pct, 1)))
            max_pct_seen = clamped
            return clamped

        def register_dir(path: str, parent_idx: int) -> int:
            d_idx = len(index.dirs)
            index.dirs.append(path)
            index.dir_direct_size.append(0)
            index.dir_total_size.append(0)
            index.dir_file_count.append(0)
            index.dir_total_files.append(0)
            index.dir_parent.append(parent_idx)
            index.dir_path_to_idx[path] = d_idx
            if parent_idx >= 0:
                index.dir_children.setdefault(parent_idx, []).append(d_idx)
            else:
                index.root_dir_indices.append(d_idx)
            return d_idx

        try:
            with self._lock:
                self._progress["estimated_total_bytes"] = estimated_total_bytes

            root_dir_items: list[tuple[str, int]] = []
            for root_path in targets:
                if os.path.isfile(root_path):
                    parent_dir = os.path.dirname(root_path) or root_path
                    d_idx = index.dir_path_to_idx.get(parent_dir)
                    if d_idx is None:
                        d_idx = register_dir(parent_dir, -1)
                        dirs_count += 1
                    try:
                        st = os.stat(root_path, follow_symlinks=False)
                        size = st.st_size
                        mtime = st.st_mtime
                        name = os.path.basename(root_path)
                        ext = os.path.splitext(name)[1].lower()
                        cat = classify_extension(ext)
                        records.append((size, mtime, ext, cat, d_idx, name))
                        files_count += 1
                        total_bytes += size
                        index.dir_direct_size[d_idx] += size
                        index.dir_file_count[d_idx] += 1
                        cat_agg[cat]["bytes"] += size
                        cat_agg[cat]["count"] += 1
                        ext_entry = ext_agg.get(ext)
                        if ext_entry is None:
                            ext_agg[ext] = [size, 1]
                        else:
                            ext_entry[0] += size
                            ext_entry[1] += 1
                    except OSError:
                        errors_count += 1
                elif os.path.isdir(root_path):
                    r_idx = register_dir(root_path, -1)
                    dirs_count += 1
                    root_dir_items.append((root_path, r_idx))

            init_weight = (1.0 / len(root_dir_items)) if root_dir_items else 1.0
            stack: list[tuple[str, int, float]] = [
                (r_path, r_idx, init_weight) for r_path, r_idx in root_dir_items
            ]
            if not stack:
                completed_weight = 1.0

            while stack:
                if self._cancel_event.is_set():
                    with self._lock:
                        self._status = "cancelled"
                        self._progress["elapsed_seconds"] = round(time.time() - started_at, 2)
                    return

                current_dir, dir_idx, dir_weight = stack.pop()
                pending_subdirs: list[tuple[str, int]] = []
                try:
                    with os.scandir(current_dir) as it:
                        for entry in it:
                            if self._cancel_event.is_set():
                                with self._lock:
                                    self._status = "cancelled"
                                    self._progress["elapsed_seconds"] = round(
                                        time.time() - started_at, 2
                                    )
                                return
                            try:
                                is_dir = entry.is_dir(follow_symlinks=False)
                                if is_dir:
                                    if _is_reparse_or_symlink(entry):
                                        continue
                                    sub_idx = register_dir(entry.path, dir_idx)
                                    dirs_count += 1
                                    pending_subdirs.append((entry.path, sub_idx))
                                else:
                                    st = entry.stat(follow_symlinks=False)
                                    if not stat.S_ISREG(st.st_mode):
                                        continue
                                    if os.name == "nt" and (
                                        getattr(st, "st_file_attributes", 0)
                                        & FILE_ATTRIBUTE_REPARSE_POINT
                                    ):
                                        continue
                                    size = st.st_size
                                    mtime = st.st_mtime
                                    name = entry.name
                                    ext = os.path.splitext(name)[1].lower()
                                    cat = classify_extension(ext)

                                    records.append((size, mtime, ext, cat, dir_idx, name))
                                    files_count += 1
                                    total_bytes += size
                                    index.dir_direct_size[dir_idx] += size
                                    index.dir_file_count[dir_idx] += 1

                                    cat_agg[cat]["bytes"] += size
                                    cat_agg[cat]["count"] += 1

                                    ext_entry = ext_agg.get(ext)
                                    if ext_entry is None:
                                        ext_agg[ext] = [size, 1]
                                    else:
                                        ext_entry[0] += size
                                        ext_entry[1] += 1
                            except OSError:
                                errors_count += 1
                except OSError:
                    errors_count += 1

                sub_weight = dir_weight / (len(pending_subdirs) + 1)
                for sub_path, sub_idx in pending_subdirs:
                    stack.append((sub_path, sub_idx, sub_weight))
                completed_weight = min(1.0, completed_weight + sub_weight)

                now = time.monotonic()
                if now - last_progress_update >= 0.15:
                    last_progress_update = now
                    pct = compute_progress_pct(total_bytes, completed_weight)
                    with self._lock:
                        self._progress["files_scanned"] = files_count
                        self._progress["dirs_scanned"] = dirs_count
                        self._progress["bytes_scanned"] = total_bytes
                        self._progress["progress_percent"] = pct
                        self._progress["errors_count"] = errors_count
                        self._progress["current_path"] = current_dir
                        self._progress["elapsed_seconds"] = round(time.time() - started_at, 2)

            with self._lock:
                self._status = "sorting"
                self._progress["files_scanned"] = files_count
                self._progress["dirs_scanned"] = dirs_count
                self._progress["bytes_scanned"] = total_bytes
                self._progress["progress_percent"] = 99.0
                self._progress["errors_count"] = errors_count
                self._progress["current_path"] = "Ordenando arquivos e analisando itens desnecessários..."

            # Sort heaviest to lightest using C-level tuple sort on first element
            records.sort(key=lambda r: r[0], reverse=True)

            # Classify unnecessary / cleanup-candidate files (already sorted heaviest -> lightest!)
            now_epoch = time.time()
            dir_contexts = [_dir_junk_context(d) for d in index.dirs]
            junk_records: list[tuple[int, float, str, str, str, str, int, str]] = []
            junk_grp_agg: dict[str, dict[str, int]] = {
                k: {"bytes": 0, "count": 0} for k in JUNK_GROUP_LABELS
            }
            total_junk_bytes = 0
            total_junk_files = 0
            safe_junk_bytes = 0
            safe_junk_files = 0

            for size, mtime, ext, _cat, dir_idx, name in records:
                res = classify_junk_record(dir_contexts[dir_idx], name, ext, size, mtime, now_epoch)
                if res is None:
                    continue
                grp_key, safety, reason = res
                junk_records.append((size, mtime, ext, grp_key, safety, reason, dir_idx, name))
                total_junk_bytes += size
                total_junk_files += 1
                junk_grp_agg[grp_key]["bytes"] += size
                junk_grp_agg[grp_key]["count"] += 1
                if safety == "safe":
                    safe_junk_bytes += size
                    safe_junk_files += 1

            # Bottom-up folder total size aggregation (dirs registered top-down, so reverse order is bottom-up!)
            for d_idx in range(len(index.dirs) - 1, -1, -1):
                index.dir_total_size[d_idx] += index.dir_direct_size[d_idx]
                index.dir_total_files[d_idx] += index.dir_file_count[d_idx]
                parent_idx = index.dir_parent[d_idx]
                if parent_idx >= 0:
                    index.dir_total_size[parent_idx] += index.dir_total_size[d_idx]
                    index.dir_total_files[parent_idx] += index.dir_total_files[d_idx]

            ext_list = [
                {
                    "ext": ext_key or "(sem extensão)",
                    "raw_ext": ext_key,
                    "bytes": vals[0],
                    "count": vals[1],
                    "category": classify_extension(ext_key),
                }
                for ext_key, vals in ext_agg.items()
            ]
            ext_list.sort(key=lambda x: x["bytes"], reverse=True)

            duration = round(time.time() - started_at, 2)
            index.files_by_size_desc = records
            index.category_stats = cat_agg
            index.ext_stats = ext_list
            index.junk_by_size_desc = junk_records
            index.junk_group_stats = junk_grp_agg
            index.total_junk_bytes = total_junk_bytes
            index.total_junk_files = total_junk_files
            index.safe_junk_bytes = safe_junk_bytes
            index.safe_junk_files = safe_junk_files
            index.total_bytes = total_bytes
            index.total_files = files_count
            index.total_dirs = dirs_count
            index.errors_count = errors_count
            index.duration_seconds = duration

            with self._lock:
                self._index = index
                self._status = "completed"
                self._progress["progress_percent"] = 100.0
                self._progress["elapsed_seconds"] = duration
                self._progress["current_path"] = "Concluído"
        except Exception as exc:
            with self._lock:
                self._status = "error"
                self._error_message = str(exc)
                self._progress["elapsed_seconds"] = round(time.time() - started_at, 2)
