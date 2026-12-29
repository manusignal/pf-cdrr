import ctypes, wx, wx.aui
_o=ctypes.CDLL('/usr/lib/libobjc.dylib'); _o.objc_getClass.restype=ctypes.c_void_p; _o.sel_registerName.restype=ctypes.c_void_p
class _R(ctypes.Structure): _fields_=[(k,ctypes.c_double) for k in 'xywh']
def msg(obj,name,*args,res=ctypes.c_void_p,types=()):
    f=ctypes.CFUNCTYPE(res,ctypes.c_void_p,ctypes.c_void_p,*types)(ctypes.cast(_o.objc_msgSend,ctypes.c_void_p).value); return f(obj,_o.sel_registerName(name.encode()),*args)
def nsapp(): return msg(_o.objc_getClass(b'NSApplication'),'sharedApplication')
def text(s): p=msg(s,'UTF8String',res=ctypes.c_char_p) if s else b''; return (p or b'').decode()
def alert_buttons():
    """Titles and screen rectangles of the buttons in the native dialog on top, top-left origin."""
    w=msg(nsapp(),'modalWindow'); found={}
    if not w: return found
    H=wx.GetDisplaySize()[1]
    def walk(v):
        subs=msg(v,'subviews'); n=msg(subs,'count',res=ctypes.c_ulong)
        for i in range(n):
            s=msg(subs,'objectAtIndex:',i,types=(ctypes.c_ulong,))
            if msg(s,'isKindOfClass:',_o.objc_getClass(b'NSButton'),res=ctypes.c_bool,types=(ctypes.c_void_p,)):
                t=text(msg(s,'title')); b=msg(s,'bounds',res=_R); r=msg(s,'convertRect:toView:',b,None,res=_R,types=(_R,ctypes.c_void_p)); r=msg(w,'convertRectToScreen:',r,res=_R,types=(_R,))
                if t and not msg(s,'isHidden',res=ctypes.c_bool): found[t]=(s,(r.x,H-r.y-r.h,r.w,r.h))
            walk(s)
    walk(msg(w,'contentView')); return found
def alert_click(t): msg(alert_buttons()[t][0],'performClick:',None,types=(ctypes.c_void_p,))
def frame(): return next(w for w in wx.GetTopLevelWindows() if 'PCB Editor' in w.GetTitle())
def toolbutton():
    for c in frame().GetChildren():
        if c.GetClassName()=='wxAuiToolBar':
            try:
                for i in range(c.GetToolCount()):
                    t=c.FindToolByIndex(i)
                    if 'ManuRouter' in (t.GetLabel()+t.GetShortHelp()): r=c.GetToolRect(t.GetId()); p=c.ClientToScreen(r.GetPosition()); return c,t.GetId(),(p.x,p.y,r.width,r.height)
            except AttributeError as e: last=repr(e)+type(c).__name__
def press_tool():
    c,i,_=toolbutton(); e=wx.CommandEvent(wx.wxEVT_TOOL,i); e.SetEventObject(c); c.GetEventHandler().ProcessEvent(e)
def menu(name):
    for m,_ in frame().GetMenuBar().GetMenus():
        for i in m.GetMenuItems():
            if i.GetItemLabelText().startswith(name): e=wx.CommandEvent(wx.wxEVT_MENU,i.GetId()); e.SetEventObject(m); return m.ProcessEvent(e)
    return False
def dialog(part): return next((w for w in wx.GetTopLevelWindows() if part in w.GetTitle() and w.IsShown()),None)
def child(p,t):
    for c in p.GetChildren():
        if hasattr(c,'GetLabel') and c.GetLabel().replace('&','').startswith(t) and c.IsShownOnScreen(): return c
        r=child(c,t)
        if r: return r
def push(b): e=wx.CommandEvent(wx.wxEVT_BUTTON,b.GetId()); e.SetEventObject(b); b.GetEventHandler().ProcessEvent(e)
def panel():
    import manurouter
    from manurouter import panel as p
    return next((w for w in wx.GetTopLevelWindows() if isinstance(w,p.Window)),None)
