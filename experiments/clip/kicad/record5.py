"""One take across KiCad and the browser. Every press goes to the real control."""
import json, shutil, subprocess, sys, threading, time, urllib.request
from pathlib import Path
sys.path.insert(0,'/Users/manusignal/Work/floor/tmp')
from kwin import windows, grab, ask; from mario import Fox
import base64
T=Path('/Users/manusignal/Work/floor/tmp'); W=Path('/private/tmp/routedemo'); OUT=T/'clip5'; shutil.rmtree(OUT,ignore_errors=True); OUT.mkdir()
A=T/'kicad/m10.0.9/KiCad/KiCad.app/Contents'; R=(120,60,1440,894); B='http://127.0.0.1:8752'
frames,clicks,caps,marks=[],[],[],[]
def api(p): return json.load(urllib.request.urlopen(B+p))
KF=subprocess.run("ps ax -o command= | grep 'port 51118' | grep -v grep | grep -o '\\-\\-api-key-file [^ ]*' | cut -d' ' -f2",shell=True,capture_output=True,text=True).stdout.strip()
def warm():
    """Run one repair in a separate workspace, so macOS has checked the fresh files, and store the model choice."""
    env={'PATH':'/usr/bin:/bin','HOME':str(W),'ROUTE_KICAD_APP':str(A.parent)}
    p=subprocess.Popen([str(W/'ManuRouter/manurouter'),'--workspace',str(W/'warm'),'--port','8752'],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    c=lambda q,d: json.load(urllib.request.urlopen(urllib.request.Request(B+q,json.dumps(d).encode(),{'Content-Type':'application/json','Origin':B})))
    for _ in range(300):
        try: api('/api/projects'); break
        except OSError: time.sleep(.5)
    x=c('/api/open',dict(path=str(W/'project/RGB_Matrix.kicad_pcb'))); x=c('/api/repair',dict(id=x['id'],version=x['version'],nets=['/IRDA'],guide=dict(layers=['B.Cu']))); print('warm',x['status']); p.terminate()
    (W/'ws/assistant.json').write_text(json.dumps(dict(endpoint='http://127.0.0.1:51118/v1',model='Qwen3.5-9B-UD-Q4_K_XL',key=open(KF).read().strip()))); time.sleep(1)
# Fresh project, already in KiCad 10 format, fresh workspace, Route warmed up once and stopped.
subprocess.run('kill $(lsof -tiTCP:8752 -sTCP:LISTEN) 2>/dev/null; rm -rf %s/ws; mkdir %s/ws; rm -f %s/project/*; cp %s/gproj/RGB_Matrix.kicad_p* %s/project/'%(W,W,W,T,W),shell=True)
pro=(W/'project/RGB_Matrix.kicad_pro').read_bytes()
subprocess.run([str(A/'Frameworks/Python.framework/Versions/Current/bin/python3'),'-c',f"import pcbnew as k; p='{W}/project/RGB_Matrix.kicad_pcb'; b=k.LoadBoard(p); k.ZONE_FILLER(b).Fill(b.Zones()); k.SaveBoard(p,b)"],capture_output=True,check=True); (W/'project/RGB_Matrix.kicad_pro').write_bytes(pro)
subprocess.run([str(W/'ManuRouter/manurouter'),'--workspace',str(W/'ws'),'--pilot-report'],env={'PATH':'/usr/bin:/bin','HOME':str(W),'ROUTE_KICAD_APP':str(A.parent)},capture_output=True)
warm(); subprocess.run(['bash',str(T/'kstart.sh'),'RGB_Matrix']); time.sleep(16); pid=int(subprocess.run(['pgrep','-f','MacOS/pcbnew'],capture_output=True,text=True).stdout.split()[0])
print(ask("exec(open('/private/tmp/routedemo/lib.py').read(),globals()); f=frame(); f.SetSize(120,60,1440,894); f.Raise(); out=[w.GetTitle() for w in wx.GetTopLevelWindows() if w.IsShown()]")); time.sleep(2); ask("menu('Zoom to Fit'); out=1"); time.sleep(1.5)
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
    P="p=panel(); "
    def idle(t=400):
        e=time.time()+t
        while time.time()<e:
            r=eval(ask(P+"out=p and (p.working, p.message.GetLabel(), list(alert_buttons()))",120))
            if r and not r[0]: return r[1]
            time.sleep(.15)
        raise TimeoutError
    def pp(what,wait=.9):
        r=eval(ask(P+f"out=p.{what}.GetScreenRect().Get()")); clicks.append((time.time()+wait,[r[0]-R[0],r[1]-R[1],r[2],r[3]])); time.sleep(wait); ask(P+f"push(p.{what}); out=1")
    time.sleep(.3); say('KiCad 10. We want one net, /IRDA, on the other side of the board.'); time.sleep(4.5)
    say('Click the ManuRouter button.'); time.sleep(.8); kpress(eval(ask('out=toolbutton()[2]')),'wx.CallAfter(press_tool); out=1')
    for _ in range(300):
        if ask("out=bool(panel())",120)=='True': break
        time.sleep(.2)
    idle(); say('A window opens inside KiCad. No browser needed.'); time.sleep(3.5)
    say('Say what you want, in plain words. Any language works.')
    r=eval(ask(P+"out=p.text.GetScreenRect().Get()")); clicks.append((time.time()+.8,[r[0]-R[0],r[1]-R[1],r[2],r[3]])); time.sleep(1)
    text='Reroute /IRDA on the bottom layer and stay away from C8.'
    for i in range(2,len(text)+2,2): ask(P+f"p.text.SetValue({text[:i]!r}); out=1")
    time.sleep(.8); say('A small language model on this computer reads it.'); pp('read'); print(idle())
    say('It filled in the net, the layer and the part to avoid. You can change them.'); time.sleep(5)
    say('Now search. KiCad checks every route.'); pp('find'); time.sleep(1.5); mark('fast'); print(idle()); mark('normal')
    say('Red is the old track, green the new one. The box around C8 stays free.'); time.sleep(5.5)
    say('Put it on the board.'); pp('apply'); print(idle()); mark('after'); time.sleep(3)
    say('Close the window and look.'); time.sleep(.6); ask(P+"p.Close(); out=1"); time.sleep(4)
    say("KiCad's own rules check has the last word."); drc(False); say('0 errors. The warnings were there before.'); time.sleep(4.5)
    ask("d=dialog('Design Rules'); push(child(d,'Delete All Markers')); out=1"); time.sleep(.4); ask("d=dialog('Design Rules'); d and d.Close(); out=1"); time.sleep(.5)
    say('Save it when you are happy.'); time.sleep(.8); kpress((R[0]+72,R[1]+32,25,25),"menu('Save'); out=1"); time.sleep(3.5); print(ask('out=(list(alert_buttons()),frame().GetTitle())'))
finally:
    stop=True; time.sleep(.2)
    (OUT/'log.json').write_text(json.dumps(dict(frames=frames,clicks=clicks,caps=caps,marks=marks)))
print(len(frames),'frames',round(frames[-1][1]-frames[0][1],1),'s')
