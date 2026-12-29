import re
s=open('/Users/manusignal/Work/floor/tmp/record2.py').read()
s=s.replace("tmp/clip2'","tmp/clip4'").replace('ffp6','ffp8')
i=s.index("    say('Part D1 was moved"); j=s.index('finally: f.close()')
s=s[:i]+'''    say('Net /IRDA runs on the top of this board: 24 mm, passing right by part C8.'); f.js("selected='/TMS'") if False else None; hold(4)
    say('Start a new repair.'); press('[data-act=new]'); f.wait("document.getElementById('ask')"); hold(.4)
    say('Say how you want it routed, in plain words.')
    text = "Reroute /IRDA on the bottom layer and stay away from C8."
    r = f.js("const r=document.getElementById('ask').getBoundingClientRect();return [r.x,r.y,r.width,r.height]"); clicks.append((time.time()+.7, r)); hold(.9)
    for i in range(2, len(text)+2, 2): f.js("document.getElementById('ask').value=arguments[0]", text[:i]); snap()
    hold(.8); say('A language model on this computer reads it.'); press('[data-act=draft]'); until("document.querySelector('#drafted h3, #drafted .error')")
    assert f.js("return !!document.querySelector('#drafted h3')"), f.js("return document.getElementById('drafted').textContent")
    say('It understood: reroute /IRDA, bottom layer only, keep away from C8.'); hold(4)
    f.js("document.querySelector('.guide').scrollIntoView({behavior:'smooth',block:'center'})"); say('The same settings can be changed by hand.'); hold(3.5)
    print('layers', f.js("return [...document.querySelectorAll('.onLayer')].map(b=>[b.value,b.checked])"), 'avoid', f.js("return document.getElementById('avoid').value"))
    say('Search for routes that follow the guidance.'); press('[data-act=run]'); until("!document.getElementById('comparison').hidden || "+E_)
    assert not f.js("const e="+E_+";return e&&e.textContent"), f.js("return "+E_+".textContent")
    st=state(); say(f"{len(st['choices'])} route{'s' if len(st['choices'])>1 else ''} passed. KiCad checked the design rules and the guidance."); hold(4)
    press('.candidate.best [data-review], [data-review]'); say('Red is the old route, green the new one. The box around C8 stays free.'); hold(5)
    say('The top layer: the old track is gone, and nothing new was added.'); press('#layers'); press('[data-layer="0"]'); hold(3.5)
    say('The bottom layer: the whole new route.'); press('#layers'); press('[data-layer="2"]'); hold(3.5)
    press('[data-act=details]'); say('The report records the request, the guidance and the checks.'); hold(4.5); press('dialog [data-act=close]')
    say('As always, nothing changes until you approve.'); hold(3)
    from collections import Counter; from math import dist
    c=next(c for c in st['choices'] if c['report']['recommended'] or len(st['choices'])==1)['report']; g=Counter()
    for t in c['geometry']['added']['tracks']: g[t[1]]+=dist(t[3:5],t[5:7])/1e6
    o=Counter()
    for t in c['geometry']['removed']['tracks']+c['geometry']['same']['tracks']:
        if t[0]=='/IRDA': o[t[1]]+=dist(t[3:5],t[5:7])/1e6
    print('new per layer',dict(g),'old per layer',dict(o)); assert g[0]==0 and o[2]==0 and 23.5<o[0]<24.5
    print(c['guided'], c['metrics'], [(a['guide'],a['result'],a['seconds']) for a in c['attempts']])
'''+s[j:]
exec(compile(s,'record4','exec'))
