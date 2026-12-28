import sys,subprocess; sys.path.insert(0,'.'); from kwin import *
click="""w=next((w for w in wx.GetTopLevelWindows() if w.GetTitle()=='KiCad Setup'),None)
def find(p,t):
    for c in p.GetChildren():
        if hasattr(c,'GetLabel') and c.GetLabel().startswith(t) and c.IsShownOnScreen(): return c
        r=find(c,t)
        if r: return r
out='gone'
if w:
    for t in ('Check for KiCad','Check for package','Enable anonymous'):
        c=find(w,t)
        if c: c.SetValue(False)
    for t in ('Start with no libraries','Start with default settings'):
        c=find(w,t)
        if c and c.IsEnabled(): c.SetValue(True); e=wx.CommandEvent(wx.wxEVT_RADIOBUTTON,c.GetId()); e.SetEventObject(c); c.ProcessEvent(e)
    b=find(w,'&Next') or find(w,'&Finish') or find(w,'Finish'); out=b.GetLabel(); wx.CallAfter(b.ProcessEvent, (lambda e:(e.SetEventObject(b),e)[1])(wx.CommandEvent(wx.wxEVT_BUTTON,b.GetId())))"""
for i in range(8):
    r=ask(click); print(r); time.sleep(1.5)
    if 'gone' in r: break
time.sleep(12)
print(ask("""f=next(w for w in wx.GetTopLevelWindows() if 'PCB Editor' in w.GetTitle()); f.SetSize(120,60,1440,894); f.Raise(); out=[(w.GetTitle(),w.GetClassName(),w.IsShown()) for w in wx.GetTopLevelWindows()]"""))
time.sleep(2); pid=int(subprocess.run(['pgrep','-f','MacOS/pcbnew'],capture_output=True,text=True).stdout.split()[0]); print(windows(pid)); grab(pid,(120,60,1440,894)).convert('RGB').save('shots/k3.png')
