import json, os, re, subprocess, sys, tempfile, threading, time
from http.server import ThreadingHTTPServer
from pathlib import Path
from bykilt import profile, session
from bykilt.cli import main
from tests.test_profile import _Sso
browser, policy = sys.argv[1:]
ID = "mmlmfjhmonkocbjadbfplnigmagldckm"
force = [f"{ID};https://clients2.google.com/service/update2/crx"]
off = policy != "none"
if os.name == "nt":
    import winreg
    base = r"Software\Policies" + ("\\Google\\Chrome" if browser == "chrome" else "\\Microsoft\\Edge")
    with winreg.CreateKey(winreg.HKEY_LOCAL_MACHINE, base + r"\ExtensionInstallForcelist") as k: winreg.SetValueEx(k, "1", 0, winreg.REG_SZ, force[0])
    if off:
        with winreg.CreateKey(winreg.HKEY_LOCAL_MACHINE, base) as k: winreg.SetValueEx(k, "RemoteDebuggingAllowed", 0, winreg.REG_DWORD, 0)
    pf = [os.environ["ProgramFiles"], os.environ["ProgramFiles(x86)"]]
    rel = r"Google\Chrome\Application\chrome.exe" if browser == "chrome" else r"Microsoft\Edge\Application\msedge.exe"
    exe = next(str(Path(d) / rel) for d in pf if (Path(d) / rel).exists())
elif sys.platform == "darwin":
    dom = "com.google.Chrome" if browser == "chrome" else "com.microsoft.Edge"
    import plistlib
    data = {"ExtensionInstallForcelist": force, **({"RemoteDebuggingAllowed": False} if off else {})}
    Path("/tmp/p.plist").write_bytes(plistlib.dumps(data))
    subprocess.run(["sudo", "mkdir", "-p", "/Library/Managed Preferences"], check=True)
    subprocess.run(["sudo", "cp", "/tmp/p.plist", f"/Library/Managed Preferences/{dom}.plist"], check=True)
    subprocess.run(["sudo", "killall", "cfprefsd"])
    exe = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" if browser == "chrome" else "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"
else:
    folder = "/etc/opt/" + ("chrome" if browser == "chrome" else "edge") + "/policies/managed"
    subprocess.run(["sudo", "mkdir", "-p", folder], check=True)
    subprocess.run(["sudo", "tee", folder + "/t.json"], input=json.dumps({"ExtensionInstallForcelist": force, **({"RemoteDebuggingAllowed": False} if off else {})}).encode(), check=True, stdout=subprocess.DEVNULL)
    exe = "google-chrome" if browser == "chrome" else "microsoft-edge"
EXT = os.path.abspath("ext")
more = [f"--load-extension={EXT}", "--disable-features=DisableLoadExtensionCommandLineSwitch"]
errlog = open("edge.log", "wb")
def open_(url): return subprocess.Popen([exe, "--no-first-run", "--no-default-browser-check", *more, url], stdout=errlog, stderr=errlog)
# 会社の設定が効いているか
with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
    c = subprocess.Popen([exe, "--no-first-run", "--remote-debugging-port=0", f"--user-data-dir={d}", "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(12); print("別フォルダのリモートデバッグ:", (Path(d) / "DevToolsActivePort").exists()); c.terminate(); time.sleep(3)
data = profile._data_folder(browser)
open_("about:blank")
ext = data / "Default" / "Extensions" / ID
for i in range(20):
    if ext.is_dir() and any(ext.iterdir()): break
    time.sleep(1)
print("拡張機能:", ext.is_dir() and [p.name for p in ext.iterdir()], i, "秒", "既定のフォルダ:", data.is_dir())
ext.mkdir(parents=True, exist_ok=True)
open_(f"chrome-extension://{ID}/manage.html")
token = None
for i in range(40):
    time.sleep(1)
    for f in (data / "Default" / "Local Storage" / "leveldb").glob("*.l*"):
        try: raw = f.read_bytes()
        except OSError as e: continue
        m = re.search(rb"auth-token.{0,8}?([\w-]{43})", raw, re.S)
        if m: token = m[1].decode()
    if token: break
print("鍵:", bool(token))
if not token:
    print("画面のログ:", Path("edge.log").read_text(errors="replace")[-3000:]); print([p.name for p in data.iterdir()][:60]); sys.stdout.flush(); os._exit(1)
server = ThreadingHTTPServer(("127.0.0.1", 0), _Sso); server.daemon_threads = True
server.app, server.idp = (f"http://{n}.localhost:{server.server_address[1]}" for n in ("app", "sso"))
server.sso, server.session, server.key = (f"dummy-{n}-0123456789abcdef" for n in ("sso", "session", "storage"))
server.codes, server.memos, server.by_post = set(), [], True
threading.Thread(target=server.serve_forever, daemon=True).start()
open_(f"{server.idp}/signin?password=dummy-password"); time.sleep(4)
work = Path(tempfile.mkdtemp()); session.folder = lambda: work / "logins"
sys.stdin.isatty = lambda: True
import builtins, getpass
builtins.input = lambda *a: print(*a) or ("y" if a else time.sleep(3) or ""); getpass.getpass = lambda *a: token
code = main(["login", "portal", "--url", server.app + "/", "--profile", browser, "--no-ask"])
print("login:", code)
flow = [{"action": "command", "url": server.app + "/"}, {"action": "fill_form", "selector": "#text", "value": "abc"}, {"action": "click", "selector": "#save"}, {"action": "wait_for", "selector": "#memo:text('abc')"}, {"action": "extract_content", "selectors": ["#who"]}, {"action": "screenshot"}]
(work / "llms.txt").write_text(json.dumps({"actions": [{"name": "demo", "type": "browser-control", "login": "portal", "flow": flow}]}), encoding="utf-8")
run = main(["--llms", str(work / "llms.txt"), "--artifacts", str(work / "a"), "run", "demo"])
print("run:", run, "書き込み:", server.memos)
for f in work.rglob("extract*.json"): print(f.read_text(encoding="utf-8"))
sys.stdout.flush(); os._exit(0 if code == 0 and run == 0 and server.memos == ["abc"] else 1)
