"""DiskLens — Entry point to launch the local web interface."""

from __future__ import annotations

import argparse
import socket
import threading
import webbrowser

from server import create_server


def find_available_port(host: str, preferred_port: int) -> int:
    """Return preferred_port if free, otherwise ask the OS for an open port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        if sock.connect_ex((host, preferred_port)) != 0:
            return preferred_port
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


def main() -> None:
    parser = argparse.ArgumentParser(description="DiskLens — Explorador de Peso de Arquivos")
    parser.add_argument("--host", default="127.0.0.1", help="Endereço de escuta (padrão: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="Porta HTTP (padrão: 8765)")
    parser.add_argument("--no-browser", action="store_true", help="Não abrir o navegador automaticamente")
    args = parser.parse_args()

    port = find_available_port(args.host, args.port)
    server = create_server(host=args.host, port=port)
    url = f"http://{args.host}:{port}"

    print("=" * 54)
    print("  DiskLens — Explorador de Peso de Arquivos")
    print(f"  Interface disponível em: {url}")
    print("  Pressione Ctrl+C para encerrar.")
    print("=" * 54)

    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nEncerrando DiskLens...")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
