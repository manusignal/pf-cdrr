"""Minimal Marionette client. Drives headless Firefox to capture the real page."""
import base64, json, socket, subprocess, sys, time
from pathlib import Path

class Fox:
    def __init__(self, profile, port=2828, size=(1500, 950)):
        Path(profile).mkdir(parents=True, exist_ok=True)
        (Path(profile)/'user.js').write_text(f'user_pref("marionette.port", {port});\n')
        self.proc = subprocess.Popen(['/Applications/Firefox.app/Contents/MacOS/firefox', '--headless', '--no-remote', '--marionette',
                                      '--profile', str(profile), f'--window-size={size[0]},{size[1]}'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(60):
            try:
                self.sock = socket.create_connection(('127.0.0.1', port), timeout=120); break
            except OSError: time.sleep(0.5)
        self.buf = b''; self.n = 0
        self._read()
        self.cmd('WebDriver:NewSession', {})
    def _read(self):
        while b':' not in self.buf: self.buf += self.sock.recv(65536)
        head, rest = self.buf.split(b':', 1); need = int(head)
        while len(rest) < need: rest += self.sock.recv(1 << 20)
        self.buf = rest[need:]
        return json.loads(rest[:need])
    def cmd(self, name, params):
        self.n += 1
        data = json.dumps([0, self.n, name, params]).encode()
        self.sock.sendall(str(len(data)).encode() + b':' + data)
        kind, ident, error, result = self._read()
        if error: raise RuntimeError(f'{name}: {error}')
        return result
    def go(self, url): self.cmd('WebDriver:Navigate', dict(url=url))
    def js(self, script, *args): return self.cmd('WebDriver:ExecuteScript', dict(script=script, args=list(args))).get('value')
    def wait(self, condition, seconds=120):
        end = time.time() + seconds
        while time.time() < end:
            if self.js('return !!(' + condition + ')'): return True
            time.sleep(0.4)
        raise TimeoutError(condition)
    def shot(self, path):
        Path(path).write_bytes(base64.b64decode(self.cmd('WebDriver:TakeScreenshot', dict(full=False))['value'])); print('saved', path)
    def close(self):
        try: self.cmd('Marionette:Quit', {})
        except Exception: pass
        self.proc.wait(timeout=20)
