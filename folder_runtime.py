"""Folder-package paths and observable WebUI startup, without extraction."""
from pathlib import Path
import json
import os
import sys
import threading
import time
import traceback
import urllib.parse
import urllib.request


ROOT = None
INFO = None
START = time.monotonic()


def publish(**values):
    target = ROOT / 'logs' / ('startup-' + str(os.getpid()) + '.json')
    target.parent.mkdir(parents=True, exist_ok=True)
    state = {'version': INFO['version'], 'pid': os.getpid(), 'architecture': 'folder-package'}
    if target.exists():
        try:
            state.update(json.loads(target.read_text(encoding='utf-8')))
        except (OSError, ValueError):
            pass
    state.update(values)
    temp = target.with_suffix('.tmp')
    temp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(temp, target)


def prepare():
    global ROOT, INFO
    resources = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent))
    INFO = json.loads((resources / 'release.json').read_text(encoding='utf-8'))
    default = Path(sys.executable).resolve().parent.parent if getattr(sys, 'frozen', False) else resources.parent
    ROOT = Path(os.environ.get('WEBUI_APP_ROOT', str(default))).resolve()
    os.chdir(ROOT)
    os.environ['CLASH_ROOT_DIR'] = str(ROOT)
    os.environ['CLASH_DATA_DIR'] = str(ROOT / 'userdata')
    os.environ['CLASH_RESOURCE_DIR'] = str(resources)
    os.environ['VIDEO100X_DATA_DIR'] = str(ROOT)
    os.environ['VIDEO100X_STATUS_FILE'] = str(ROOT / 'logs' / 'video100x-status.json')
    os.environ['PSD_EXPORTER_DATA_DIR'] = str(ROOT)
    os.environ['APP_RUNTIME_ROOT'] = str(ROOT)
    os.environ['APP_SESSION_FILE'] = str(ROOT / 'logs' / ('session-' + str(os.getpid()) + '.json'))
    (ROOT / 'logs').mkdir(parents=True, exist_ok=True)
    publish(status='starting')
    old_hook = sys.excepthook

    def error_hook(kind, error, tb):
        publish(status='error', error=''.join(traceback.format_exception(kind, error, tb)))
        old_hook(kind, error, tb)

    sys.excepthook = error_hook
    if INFO['ui'] != 'webui':
        return
    import webview
    original_create = webview.create_window
    original_start = webview.start

    def create_window(*args, **kwargs):
        title = INFO['displayName'] + ' v' + INFO['version']
        if args:
            args = (title,) + args[1:]
        else:
            kwargs['title'] = title
        window = original_create(*args, **kwargs)
        url = kwargs.get('url', args[1] if len(args) > 1 else None)
        publish(url=url, port=urllib.parse.urlsplit(url).port if url else None)
        window.events.loaded += lambda: threading.Thread(target=observe_ready, args=(window, url), daemon=True).start()
        return window

    def start(*args, **kwargs):
        kwargs.setdefault('icon', str(resources / INFO['icon']))
        return original_start(*args, **kwargs)

    webview.create_window = create_window
    webview.start = start


def observe_ready(window, url):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    origin = urllib.parse.urlunsplit(urllib.parse.urlsplit(url)._replace(path='', query='', fragment=''))
    deadline = time.monotonic() + 40
    last_error = ''
    while time.monotonic() < deadline:
        try:
            frame = window.evaluate_js("""(() => ({domReady: document.readyState === 'complete',
                width: innerWidth, height: innerHeight, elements: document.body ? document.body.children.length : 0,
                text: document.body ? document.body.innerText.length : 0, bridge: !!window.pywebview?.api,
                title: document.title}))()""")
            if not frame or not frame['domReady'] or not frame['width'] or not frame['height'] or not frame['text'] or not frame['bridge']:
                raise RuntimeError('Waiting for DOM, content, layout and bridge')
            with opener.open(origin + '/health', timeout=2) as response:
                health = json.load(response)
            with opener.open(origin + '/ready', timeout=2) as response:
                ready = json.load(response)
            sid = health.get('sessionId') or health.get('session_id')
            if not sid or sid != (ready.get('sessionId') or ready.get('session_id')):
                raise RuntimeError('Health/Ready session mismatch')
            if health.get('ok') is False or health.get('status') not in (None, 'ok'):
                raise RuntimeError('Health is not ready')
            if ready.get('ready') is False or ready.get('firstFrameReady') is False or ready.get('ok') is False:
                raise RuntimeError('Waiting for application first frame')
            # PSD separately reports the actual browser initialization POST.
            if INFO['id'] == 'psd':
                with opener.open(origin + '/first-frame', timeout=2) as response:
                    first = json.load(response)
                if first.get('firstFrameReady') is not True or first.get('sessionId') != sid:
                    raise RuntimeError('Waiting for PSD browser initialization')
            footer = INFO['version'] + ' · by catxuan'
            window.evaluate_js("""(() => { const text = %s;
                document.title = %s;
                if (!document.body.innerText.includes(text)) {
                  let node = document.getElementById('app-release-info');
                  if (!node) { node = document.createElement('div'); node.id = 'app-release-info';
                    node.style.cssText = 'font-size:11px;text-align:center;opacity:.7;padding:3px'; document.body.appendChild(node); }
                  node.textContent = text;
                } })()""" % (json.dumps(footer), json.dumps(INFO['displayName'] + ' v' + INFO['version'])))
            publish(status='ready', health=health, ready=ready, sessionId=sid, firstFrame=frame,
                    checks=['PortBound', 'HealthOK', 'ReadyOK', 'SessionMatch', 'PageLoadOK', 'FirstFrameReady'],
                    durationMs=round((time.monotonic() - START) * 1000))
            return
        except Exception as error:
            last_error = str(error)
            time.sleep(.1)
    publish(status='error', error='Startup observation timed out: ' + last_error)
