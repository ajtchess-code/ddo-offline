"""Trace GraphicsCore startup from a running DDO launcher. See docs/RESEARCH.md."""

import json
import sys
from queue import Empty, Queue
from pathlib import PureWindowsPath
import frida

TRACE = r"""
function ptrAt(p) {
    try { return p.readPointer(); } catch (_) { return NULL; }
}

if (Process.arch !== "x64" || Process.mainModule.name.toLowerCase() !== "dndclient64.exe") {
    throw new Error("Expected dndclient64.exe");
}

const factories = new Set();
const observer = Process.attachModuleObserver({
    onAdded(module) {
        if (!/^(D3D10|D3D11|OpenGL|Null)GraphicsCore\.dll$/i.test(module.name)) return;
        send({event: "renderer_loaded", renderer: module.name});
        const exchange = module.findExportByName("GraphicsCoreDLLInterface_ExchangeData");
        if (exchange === null) return;
        Interceptor.attach(exchange, {
            onEnter(args) {
                this.version = args[0].toInt32();
                this.output = args[2];
            },
            onLeave(result) {
                const accepted = (result.toInt32() & 255) !== 0;
                const factory = accepted ? ptrAt(this.output) : NULL;
                send({event: "exchange", version: this.version, accepted,
                      factoryProduced: !factory.isNull()});
                const method = ptrAt(ptrAt(factory));
                if (method.isNull() || factories.has(method.toString())) return;
                Interceptor.attach(method, {
                    onEnter(args) {
                        this.status = args[1];
                        this.device = args[4];
                    },
                    onLeave() {
                        let hr = null;
                        try { hr = this.status.readU32(); } catch (_) {}
                        send({event: "create_device", hresult: hr,
                              deviceProduced: !ptrAt(this.device).isNull()});
                    }
                });
                factories.add(method.toString());
            }
        });
    }
});
"""

device = frida.get_local_device()
launcher = device.attach(int(sys.argv[1]))
sessions = [launcher]
scripts = []

def emit(event):
    print(json.dumps(event), flush=True)

def on_child(child):
    try:
        path = getattr(child, "path", None) or getattr(child, "identifier", None) or ""
        name = PureWindowsPath(path).name.lower()
        if not name:
            name = next((p.name.lower() for p in device.enumerate_processes()
                         if p.pid == child.pid), "")
        emit({"event": "child", "name": name, "pid": child.pid})
        if name in {"dndclient64.exe", "program"}:
            session = device.attach(child.pid)
            sessions.append(session)
            script = session.create_script(TRACE)
            scripts.append(script)
            script.on("message", lambda message, data: emit(message.get("payload", message)))
            emit({"event": "installing_hooks", "pid": child.pid})
            script.load()
            emit({"event": "hooks_installed", "pid": child.pid})
        elif name in {"dndlauncher.exe", "turbineinvoker.exe", "clientlauncher.exe"}:
            helper = device.attach(child.pid)
            sessions.append(helper)
            helper.enable_child_gating()
    except Exception as error:
        emit({"event": "trace_error", "error": str(error)})
    finally:
        try:
            emit({"event": "resuming_client", "pid": child.pid})
            device.resume(child.pid)
        except Exception as error:
            emit({"event": "resume_error", "error": str(error)})

pending = Queue()
device.on("child-added", lambda child: pending.put(child))
try:
    launcher.enable_child_gating()
    emit({"event": "ready", "message": "Click Play now"})
    while True:
        try:
            child = pending.get(timeout=0.25)
        except Empty:
            continue
        on_child(child)
except KeyboardInterrupt:
    pass
finally:
    for session in reversed(sessions):
        if not session.is_detached:
            session.detach()
