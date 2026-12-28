"""Record the flow in real time. Also log where each click lands and what is happening, for the overlay."""
import base64, json, shutil, sys, time
from pathlib import Path
sys.path.insert(0, '/Users/manusignal/Work/floor/tmp')
from mario import Fox
OUT = Path('/Users/manusignal/Work/floor/tmp/clip2'); shutil.rmtree(OUT, ignore_errors=True); OUT.mkdir()
f = Fox('/Users/manusignal/Work/floor/tmp/ffp6'); frames, clicks, caps = [], [], []
def snap():
    data = base64.b64decode(f.cmd('WebDriver:TakeScreenshot', dict(full=False))['value'])
    p = OUT/f'f{len(frames):05d}.png'; p.write_bytes(data); frames.append((p.name, time.time()))
def hold(s):
    end = time.time()+s
    while time.time() < end: snap()
def until(cond, limit=600):
    end = time.time()+limit
    while time.time() < end:
        snap()
        if f.js('return !!('+cond+')'): return
    raise TimeoutError(cond)
def state():
    import urllib.request as u; return json.load(u.urlopen('http://127.0.0.1:8746/api/board/1'))
def say(text): caps.append((time.time(), text)); print(text, flush=True)
def press(sel):
    """Travel time for the drawn cursor, then the real click."""
    r = f.js("const r=document.querySelector(arguments[0]).getBoundingClientRect();return [r.x,r.y,r.width,r.height]", sel)
    clicks.append((time.time()+0.9, r)); hold(0.9)
    f.js("document.querySelector(arguments[0]).click()", sel); hold(0.35)
E_ = "document.querySelector('dialog .error:not([hidden])')"
try:
    f.cmd('WebDriver:SetWindowRect', dict(width=1440, height=980))
    f.go('http://127.0.0.1:8746/'); f.wait("document.querySelector('#panel h1')"); time.sleep(1)
    say('Part D1 was moved 2 mm. KiCad now reports 7 errors and 1 open connection.'); hold(4)
    say('Start a new repair.'); press('[data-act=new]'); f.wait("document.getElementById('ask')"); hold(.4)
    say('Describe the change in plain words.')
    text = "I moved D1. Reroute its nets and also /PHOTO, +3V3 and GND. Keep /TCK as it is."
    r = f.js("const r=document.getElementById('ask').getBoundingClientRect();return [r.x,r.y,r.width,r.height]"); clicks.append((time.time()+.7, r)); hold(.9)
    for i in range(2, len(text)+2, 2): f.js("document.getElementById('ask').value=arguments[0]", text[:i]); snap()
    hold(1)
    say('A language model running on this computer reads the request.'); press('[data-act=draft]')
    until("document.querySelector('#drafted h3, #drafted .error')")
    assert f.js("return !!document.querySelector('#drafted h3')"), 'draft was blocked'
    say('Code checks its answer. Every net is listed with the reason it was chosen.'); hold(4.5)
    say('/TCK stays protected. You can still change the selection.')
    f.js("document.getElementById('picklist').scrollIntoView({behavior:'smooth',block:'end'})"); hold(3)
    say('Search for repairs.'); press('[data-act=run]')
    say('The router tries several repairs. KiCad checks each one with the project rules.')
    until("!document.getElementById('comparison').hidden || "+E_)
    st = state(); n = len(st['choices']); m = next(c for c in st['choices'] if c['report']['recommended'])['report']['metrics']
    assert next(c for c in st['choices'] if c['report']['recommended'])['report'].get('kept') and all(c['checks']['native']['errors'] == 0 and c['checks']['native']['unconnected'] == 0 for c in st['choices'])
    assert (st['prior']['native']['errors'], st['prior']['native']['unconnected']) == (7, 1)
    say(f'{n} repairs passed KiCad\'s checks. The recommended one changes the least track.'); hold(4.5)
    say('Compare the boards before the repair...'); press('#comparison [data-view=before]'); hold(1.3)
    say('...after the repair...'); press('#comparison [data-view=after]'); hold(1.3)
    say('...and the difference. Green was added, red was removed.'); press('#comparison [data-view=diff]'); hold(1.8)
    say('Open the recommended repair.'); press('.candidate.best [data-review]')
    say(f"Only {m['removed']:.0f} mm of old track is removed. Everything grey is untouched."); hold(4.5)
    say('Look at the evidence.'); press('[data-act=details]')
    say('KiCad reports 0 errors and 0 open connections, with the custom rule loaded.'); hold(4)
    say('The report keeps the written request and the reason for every net.')
    f.js("const h=[...document.querySelectorAll('dialog h3')].find(e=>e.textContent.includes('Written request'));h&&h.scrollIntoView({behavior:'smooth',block:'start'})"); hold(4)
    press('dialog [data-act=close]')
    say('Nothing changes until a person approves.'); press('[data-act=approve]'); hold(2.2); press('[data-act=confirm-approve]')
    until("document.querySelector('.status.yes')", 60)
    say('Approved. It can be written to the KiCad project, or rolled back.'); hold(4.5)
    print(state()['status'], m)
finally: f.close()
(OUT/'log.json').write_text(json.dumps(dict(frames=frames, clicks=clicks, caps=caps)))
print(len(frames), 'frames', round(frames[-1][1]-frames[0][1], 1), 's')
