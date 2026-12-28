"""Demo recording only. Runs snippets inside KiCad so real buttons can be pressed in step with the recorder."""
import os, traceback, wx, pcbnew, webbrowser
W='/private/tmp/routedemo'; opened=[]; webbrowser.open=lambda u,*a,**k: opened.append(u) or True
G=dict(wx=wx,pcbnew=pcbnew,opened=opened)
def poll():
    p=W+'/cmd.py'
    if os.path.exists(p):
        code=open(p).read(); os.remove(p); G['out']=None
        # Schedule the next poll first, since a snippet may open a modal dialog.
        wx.CallLater(120,poll)
        try: exec(code,G); r=repr(G.get('out'))
        except Exception: r='ERR '+traceback.format_exc()
        open(W+'/res.tmp','w').write(r); os.replace(W+'/res.tmp',W+'/res.txt'); return
    wx.CallLater(120,poll)
wx.CallLater(3000,poll)
