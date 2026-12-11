"""Start Scoresheet Organizer: `python run.py` opens it in your browser."""
import argparse
import multiprocessing
import os
import secrets
import threading
import webbrowser


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default='127.0.0.1', help='Use 0.0.0.0 to reach it from other computers (a token is then required).')
    parser.add_argument('--port', type=int, default=8000)
    parser.add_argument('--runs-dir', default=None, help='Where detection runs are stored.')
    parser.add_argument('--token', default=os.environ.get('SSO_TOKEN'))
    parser.add_argument('--no-browser', action='store_true', help='Do not open the browser automatically.')
    parser.add_argument('--web', action='store_true', help=argparse.SUPPRESS)  # old spelling, still accepted
    args = parser.parse_args(argv)
    token = args.token
    local = args.host in ('127.0.0.1', 'localhost', '::1')
    if not local and not token:
        token = secrets.token_urlsafe(16)
        print(f'Listening beyond this computer: an access token is required. Token: {token}')
    from src.settings import apply_environment
    apply_environment()   # settings.json: keep the app's files on another drive
    import uvicorn
    from src.web import create_app
    url = f'http://{"127.0.0.1" if local else args.host}:{args.port}/' + (f'?token={token}' if token and not local else '')
    if not args.no_browser:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    print(f'Scoresheet Organizer is running at {url}\nClose this window (or press Ctrl+C) to stop it.')
    uvicorn.run(create_app(runs_dir=args.runs_dir, token=token), host=args.host, port=args.port, log_level='warning')


if __name__ == '__main__':
    multiprocessing.freeze_support()
    main()
