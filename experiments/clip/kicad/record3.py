"""One take across KiCad and the browser. Every press goes to the real control."""
import json, shutil, subprocess, sys, threading, time, urllib.request
from pathlib import Path
sys.path.insert(0,'/Users/manusignal/Work/floor/tmp')
from kwin import windows, grab, ask; from mario import Fox
import base64
T=Path('/Users/manusignal/Work/floor/tmp'); W=Path('/private/tmp/routedemo'); OUT=T/'clip3'; shutil.rmtree(OUT,ignore_errors=True); OUT.mkdir()
A=T/'kicad/m10.0.9/KiCad/KiCad.app/Contents'; R=(120,60,1440,894); B='http://127.0.0.1:8752'
frames,clicks,caps,marks=[],[],[],[]
def api(p): return json.load(urllib.request.urlopen(B+p))
# Fresh project, already in KiCad 10 format, fresh workspace, Route warmed up once and stopped.
subprocess.run('kill $(lsof -tiTCP:8752 -sTCP:LISTEN) 2>/dev/null; rm -rf %s/ws; mkdir %s/ws; cp %s/intent_ws/project/RGB_Matrix_Move.kicad_* %s/project/'%(W,W,T,W),shell=True)
pro=(W/'project/RGB_Matrix_Move.kicad_pro').read_bytes()
subprocess.run([str(A/'Frameworks/Python.framework/Versions/Current/bin/python3'),'-c',f"import pcbnew as k; p='{W}/project/RGB_Matrix_Move.kicad_pcb'; b=k.LoadBoard(p); k.ZONE_FILLER(b).Fill(b.Zones()); k.SaveBoard(p,b)"],capture_output=True,check=True); (W/'project/RGB_Matrix_Move.kicad_pro').write_bytes(pro)
subprocess.run([str(W/'ManuRouter/manurouter'),'--workspace',str(W/'ws'),'--pilot-report'],env={'PATH':'/usr/bin:/bin','HOME':str(W),'ROUTE_KICAD_APP':str(A.parent)},capture_output=True)
subprocess.run(['bash',str(T/'kstart.sh')]); time.sleep(16); pid=int(subprocess.run(['pgrep','-f','MacOS/pcbnew'],capture_output=True,text=True).stdout.split()[0])
print(ask("exec(open('/private/tmp/routedemo/lib.py').read(),globals()); f=frame(); f.SetSize(120,60,1440,894); f.Raise(); out=[w.GetTitle() for w in wx.GetTopLevelWindows() if w.IsShown()]")); time.sleep(2); ask("menu('Zoom to Fit'); out=1"); time.sleep(1.5)
f=Fox('/Users/manusignal/Work/floor/tmp/ffp7'); f.cmd('WebDriver:SetWindowRect',dict(width=1440,height=980))
mode='kicad'; stop=False
def camera():
    while not stop:
        if mode=='kicad':
            t=time.time(); im=grab(pid,R).convert('RGB'); p=OUT/f'f{len(frames):05d}.jpg'; im.save(p,quality=95); frames.append((p.name,t,'k')); time.sleep(.02)
        else: time.sleep(.02)
cam=threading.Thread(target=camera,daemon=True); cam.start()
def snap():
    t=time.time(); p=OUT/f'f{len(frames):05d}.png'; p.write_bytes(base64.b64decode(f.cmd('WebDriver:TakeScreenshot',dict(full=False))['value'])); frames.append((p.name,t,'b'))
def hold(s):
    e=time.time()+s
    while time.time()<e: snap() if mode=='browser' else time.sleep(.03)
def say(x): caps.append((time.time(),x)); print(round(time.time()-frames[0][1],1) if frames else 0,x,flush=True)
def mark(x): marks.append((time.time(),x))
def kpress(rect,code):
    r=[rect[0]-R[0],rect[1]-R[1],rect[2],rect[3]]; clicks.append((time.time()+.9,r)); time.sleep(.9); ask(code)
def alert(t,wait=60):
    e=time.time()+wait
    while time.time()<e:
        r=eval(ask("out={k:v[1] for k,v in alert_buttons().items()}"))
        if t in r: return r[t]
        time.sleep(.1)
    raise TimeoutError(t)
def bpress(sel):
    clicks.append((time.time()+.9,f.js("const r=document.querySelector(arguments[0]).getBoundingClientRect();return [r.x,r.y,r.width,r.height]",sel))); hold(.9); f.js("document.querySelector(arguments[0]).click()",sel); hold(.35)
def until(c,limit=300):
    e=time.time()+limit
    while time.time()<e:
        snap()
        if f.js('return !!('+c+')'): return
    raise TimeoutError(c)
def drc(close):
    ask("menu('Design Rules'); out=1"); time.sleep(1.2); r=eval(ask("out=child(dialog('Design Rules'),'Run DRC').GetScreenRect().Get()")); kpress(r,"push(child(dialog('Design Rules'),'Run DRC')); out=1"); time.sleep(4.5)
    if close: ask("d=dialog('Design Rules'); push(child(d,'Delete All Markers')); out=1"); time.sleep(.5); print(ask("out=list(alert_buttons())")); ask("d=dialog('Design Rules'); d and d.Close(); out=1"); time.sleep(.6)
try:
    time.sleep(.3); say('This is KiCad 10. Part D1 was moved 2 mm, so its connection is broken.'); hold(5)
    say("KiCad's own rules check finds errors and a missing connection."); drc(True)
    say('Step 1. Click the ManuRouter button in KiCad.'); hold(1.2); kpress(eval(ask('out=toolbutton()[2]')),'wx.CallAfter(press_tool); out=1')
    e=time.time()+90
    while time.time()<e:
        o=eval(ask('out=opened',90))
        if o: break
    url=o[-1]; print(url); f.go(url); f.wait("document.querySelector('#panel h1')"); time.sleep(.6)
    mode='browser'; say('Your board opens in ManuRouter, in the browser.'); hold(4)
    st=api('/api/board/1'); n=st['layout']['native']; assert st['assistant'] is False; assert (n['errors'],n['unconnected'])==(7,1),(n['errors'],n['unconnected'])
    say('Step 2. Ask for a repair.'); bpress('[data-act=new]'); f.wait("document.getElementById('picklist')"); say('The broken nets are already selected.'); hold(3.2)
    bpress('[data-act=run]'); say('ManuRouter tries several repairs. KiCad checks each one.'); hold(1.5); mark('fast'); until("!document.getElementById('comparison').hidden || document.querySelector('dialog .error:not([hidden])')"); mark('normal')
    st=api('/api/board/1'); best=next(c for c in st['choices'] if c['report']['recommended']); assert best['report'].get('kept') and all(c['checks']['native']['errors']==0==c['checks']['native']['unconnected'] for c in st['choices'])
    say(f"{len(st['choices'])} repairs passed with 0 errors. The recommended one changes the least."); hold(4.5)
    bpress('.candidate.best [data-review]'); say('Green is new track, red is removed. Everything else stays.'); hold(5)
    say('Approve it.'); bpress('[data-act=approve]'); hold(1.5); bpress('[data-act=confirm-approve]'); until("document.querySelector('.status.yes')",60); say('Approved. Back to KiCad.'); hold(2.5)
    mode='kicad'; time.sleep(.2); say('Step 3. Click the same button again.'); hold(1.5); kpress(eval(ask('out=toolbutton()[2]')),'wx.CallAfter(press_tool); out=1')
    r=alert('Yes'); say('KiCad asks before anything changes.'); hold(3); kpress(r,"alert_click('Yes'); out=1")
    r=alert('OK'); say('The repair is now on the open board.'); hold(3.2); kpress(r,"alert_click('OK'); out=1"); mark('after'); hold(3.5)
    say('Check it yourself with KiCad\'s own rules check.'); drc(False)
    print('tracks',ask('out=len(pcbnew.GetBoard().GetTracks())')); say('No errors and no missing connections. The warnings left were there before.'); hold(4.5); ask("d=dialog('Design Rules'); push(child(d,'Delete All Markers')); out=1"); time.sleep(.4); ask("d=dialog('Design Rules'); d and d.Close(); out=1"); time.sleep(.6)
    say('Then save it. ManuRouter never saves your board for you.'); hold(1); kpress((R[0]+72,R[1]+32,25,25),"menu('Save'); out=1"); hold(4); print('buttons',ask('out=list(alert_buttons())'),ask('out=frame().GetTitle()'))
finally:
    stop=True; time.sleep(.2); f.close()
    (OUT/'log.json').write_text(json.dumps(dict(frames=frames,clicks=clicks,caps=caps,marks=marks)))
print(len(frames),'frames',round(frames[-1][1]-frames[0][1],1),'s')
