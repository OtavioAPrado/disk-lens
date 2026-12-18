"""DiskLens — Local HTTP server and REST API."""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import json
import mimetypes
import os
import subprocess
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from scanner import DiskScanner, get_quick_folders, get_windows_drives, is_protected_path

BASE_DIR = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
STATIC_DIR = os.path.join(BASE_DIR, "static")
_is_protected_path = is_protected_path


def move_to_recycle_bin(path: str) -> tuple[bool, str]:
    """Safely send a single existing file to the Windows Recycle Bin."""
    norm = os.path.normpath(path)
    if not os.path.isfile(norm):
        return False, "Arquivo não encontrado no disco."
    if _is_protected_path(norm):
        return False, "Por segurança, arquivos de pastas críticas do Windows não podem ser removidos por aqui."

    if os.name != "nt":
        return False, "Envio para a Lixeira disponível apenas no Windows."

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", ctypes.wintypes.HWND),
            ("wFunc", ctypes.wintypes.UINT),
            ("pFrom", ctypes.wintypes.LPCWSTR),
            ("pTo", ctypes.wintypes.LPCWSTR),
            ("fFlags", ctypes.c_uint16),
            ("fAnyOperationsAborted", ctypes.wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", ctypes.wintypes.LPCWSTR),
        ]

    FO_DELETE = 3
    FOF_ALLOWUNDO = 0x0040
    FOF_NOCONFIRMATION = 0x0010
    FOF_SILENT = 0x0004

    op = SHFILEOPSTRUCTW()
    op.hwnd = None
    op.wFunc = FO_DELETE
    op.pFrom = norm + "\0\0"
    op.pTo = None
    op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT
    op.fAnyOperationsAborted = False
    op.hNameMappings = None
    op.lpszProgressTitle = None

    res = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if res != 0 or op.fAnyOperationsAborted:
        return False, f"Não foi possível mover para a Lixeira (código {res})."
    return True, "Arquivo enviado para a Lixeira com sucesso."


def open_in_explorer(path: str) -> tuple[bool, str]:
    """Open Windows Explorer selecting the file or opening the folder."""
    norm = os.path.normpath(path)
    if not os.path.exists(norm):
        return False, "Caminho não encontrado no disco."
    if os.name != "nt":
        return False, "Abertura no Explorer disponível apenas no Windows."
    try:
        if os.path.isfile(norm):
            subprocess.Popen(["explorer", f"/select,{norm}"])
        else:
            subprocess.Popen(["explorer", norm])
        return True, "Aberto no Windows Explorer."
    except OSError as exc:
        return False, f"Falha ao abrir Explorer: {exc}"


def pick_folder_dialog() -> str | None:
    """Open a native folder browser dialog in a short-lived Python subprocess."""
    code = (
        "import tkinter as tk; from tkinter import filedialog; "
        "r = tk.Tk(); r.withdraw(); r.attributes('-topmost', True); "
        "p = filedialog.askdirectory(title='Selecionar pasta para analisar'); "
        "print(p or ''); r.destroy()"
    )
    try:
        proc = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            timeout=120,
        )
        selected = proc.stdout.strip()
        return os.path.normpath(selected) if selected else None
    except Exception:
        return None


class DiskLensHandler(BaseHTTPRequestHandler):
    """HTTP request handler serving static UI assets and DiskLens JSON API."""

    scanner: DiskScanner

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Suppress noisy per-request logs in console
        return

    def _send_json(self, payload: Any, status: HTTPStatus = HTTPStatus.OK) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def _serve_static(self, rel_path: str) -> None:
        clean = rel_path.lstrip("/") or "index.html"
        safe_path = os.path.normpath(os.path.join(STATIC_DIR, clean))
        if not safe_path.startswith(os.path.normpath(STATIC_DIR)) or not os.path.isfile(safe_path):
            self.send_error(HTTPStatus.NOT_FOUND, "Arquivo não encontrado")
            return

        mime, _ = mimetypes.guess_type(safe_path)
        if safe_path.endswith(".css"):
            mime = "text/css; charset=utf-8"
        elif safe_path.endswith(".js"):
            mime = "application/javascript; charset=utf-8"
        elif safe_path.endswith(".html"):
            mime = "text/html; charset=utf-8"
        elif not mime:
            mime = "application/octet-stream"

        with open(safe_path, "rb") as f:
            data = f.read()

        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path == "/api/health":
            self._send_json({"ok": True})
            return

        if path == "/api/drives":
            self._send_json(
                {
                    "drives": get_windows_drives(),
                    "quick_folders": get_quick_folders(),
                }
            )
            return

        if path == "/api/scan/status":
            self._send_json(self.scanner.get_status())
            return

        if path == "/api/files":
            offset = max(0, int(qs.get("offset", ["0"])[0]))
            limit = min(500, max(1, int(qs.get("limit", ["100"])[0])))
            search = qs.get("q", [""])[0]
            category = qs.get("category", [""])[0]
            ext = qs.get("ext", [""])[0]
            drive = qs.get("drive", [""])[0]
            min_size = max(0, int(qs.get("min_size", ["0"])[0]))
            sort_by = qs.get("sort", ["size_desc"])[0]

            result = self.scanner.query_files(
                offset=offset,
                limit=limit,
                search=search,
                category=category,
                ext=ext,
                drive=drive,
                min_size=min_size,
                sort_by=sort_by,
            )
            self._send_json(result)
            return

        if path == "/api/folders":
            folder_path = qs.get("path", [""])[0]
            limit = min(300, max(1, int(qs.get("limit", ["150"])[0])))
            self._send_json(self.scanner.query_folders(path=folder_path, limit=limit))
            return

        if path == "/api/treemap":
            limit = min(100, max(5, int(qs.get("limit", ["40"])[0])))
            self._send_json(self.scanner.query_treemap(limit=limit))
            return

        if path == "/api/junk":
            offset = max(0, int(qs.get("offset", ["0"])[0]))
            limit = min(500, max(1, int(qs.get("limit", ["100"])[0])))
            group = qs.get("group", [""])[0]
            safety = qs.get("safety", [""])[0]
            search = qs.get("q", [""])[0]
            min_size = max(0, int(qs.get("min_size", ["0"])[0]))
            self._send_json(
                self.scanner.query_junk(
                    offset=offset,
                    limit=limit,
                    group=group,
                    safety=safety,
                    search=search,
                    min_size=min_size,
                )
            )
            return

        if path == "/api/junk/safe-paths":
            group = qs.get("group", [""])[0]
            limit = min(1000, max(1, int(qs.get("limit", ["500"])[0])))
            self._send_json({"paths": self.scanner.get_safe_junk_paths(group=group, limit=limit)})
            return

        if path == "/" or not path.startswith("/api/"):
            self._serve_static("index.html" if path == "/" else path)
            return

        self._send_json({"error": "Endpoint não encontrado"}, HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path

        try:
            body = self._read_json_body()
        except Exception:
            self._send_json({"error": "JSON inválido"}, HTTPStatus.BAD_REQUEST)
            return

        if path == "/api/scan":
            mode = body.get("mode", "custom")
            if mode == "all":
                targets = [d["path"] for d in get_windows_drives()]
            else:
                targets = body.get("targets", [])
            if isinstance(targets, str):
                targets = [targets]
            ok, msg = self.scanner.start_scan(targets)
            status = HTTPStatus.OK if ok else HTTPStatus.CONFLICT
            self._send_json({"ok": ok, "message": msg}, status)
            return

        if path == "/api/scan/cancel":
            cancelled = self.scanner.cancel_scan()
            self._send_json({"ok": cancelled})
            return

        if path == "/api/pick-folder":
            selected = pick_folder_dialog()
            self._send_json({"ok": bool(selected), "path": selected or ""})
            return

        if path == "/api/open-location":
            target = str(body.get("path", "")).strip()
            ok, msg = open_in_explorer(target)
            self._send_json({"ok": ok, "message": msg}, HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST)
            return

        if path == "/api/trash":
            target = str(body.get("path", "")).strip()
            ok, msg = move_to_recycle_bin(target)
            if ok:
                self.scanner.remove_file_from_index(target)
            self._send_json({"ok": ok, "message": msg}, HTTPStatus.OK if ok else HTTPStatus.BAD_REQUEST)
            return

        if path == "/api/trash-batch":
            raw_paths = body.get("paths", [])
            if not isinstance(raw_paths, list) or not raw_paths:
                self._send_json({"ok": False, "message": "Nenhum arquivo selecionado."}, HTTPStatus.BAD_REQUEST)
                return
            removed_count = 0
            failed_count = 0
            errors: list[str] = []
            for raw_item in raw_paths[:500]:
                target = str(raw_item).strip()
                if not target:
                    continue
                ok, msg = move_to_recycle_bin(target)
                if ok:
                    self.scanner.remove_file_from_index(target)
                    removed_count += 1
                else:
                    failed_count += 1
                    if len(errors) < 5:
                        errors.append(f"{os.path.basename(target)}: {msg}")
            self._send_json(
                {
                    "ok": removed_count > 0,
                    "removed_count": removed_count,
                    "failed_count": failed_count,
                    "errors": errors,
                    "message": (
                        f"{removed_count} arquivo(s) enviado(s) para a Lixeira."
                        if failed_count == 0
                        else f"{removed_count} removido(s), {failed_count} falha(s)."
                    ),
                }
            )
            return

        self._send_json({"error": "Endpoint não encontrado"}, HTTPStatus.NOT_FOUND)


def create_server(host: str = "127.0.0.1", port: int = 8765, scanner: DiskScanner | None = None) -> ThreadingHTTPServer:
    """Instantiate the ThreadingHTTPServer bound to host:port."""
    active_scanner = scanner or DiskScanner()

    class BoundHandler(DiskLensHandler):
        scanner = active_scanner

    return ThreadingHTTPServer((host, port), BoundHandler)
