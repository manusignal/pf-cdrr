"""Edit the take: pointer, click highlights, captions, step number, enlarged view, and a labelled speed-up."""
import json, subprocess, sys
from bisect import bisect_right
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
D=Path('/Users/manusignal/Work/floor/tmp/clip3'); log=json.loads((D/'log.json').read_text()); F,K=log['frames'],log['caps']; M={n:t for t,n in log['marks']}
C=[(t-.34,r) for t,r in log['clicks']]; t0,t1=F[0][1],F[-1][1]+.4; times=[f[1] for f in F]; W,H,BAR=1440,894,92; HH=H+BAR; SP=8
font=lambda s: ImageFont.truetype('/System/Library/Fonts/SFNS.ttf',s); big,small=font(30),font(19); Y=(255,214,64); G=(184,243,106)
fast=(M['fast'],M['normal']); 
def real(v):     # video time to recorded time
    a=fast[0]-t0; d=(fast[1]-fast[0])/SP
    return t0+(v if v<a else a+(v-a)*SP if v<a+d else v+(fast[1]-fast[0])-d)
n=int(((t1-t0)-(fast[1]-fast[0])*(1-1/SP))*30)
load=lambda k: Image.open(D/F[k][0]).convert('RGB').crop((0,0,W,H)); at=lambda t: load(max(0,bisect_right(times,t)-1))
box=(583,652,683,717); zoom=lambda im: im.crop(box).resize((236,153),Image.LANCZOS); before,after=zoom(at(t0+4)),zoom(at(M['after']+2.5))
applied=next(t for t,x in K if 'on the open board' in x)
ptr=[(0,0),(0,25),(6,19.5),(10.5,29),(15,27),(10.6,17.8),(19,17.8)]; mid=lambda r:(r[0]+r[2]*.5,r[1]+r[3]*.55); stops=[(t0,(900,560))]+[(t,mid(r)) for t,r in C]
out=subprocess.Popen(['ffmpeg','-y','-loglevel','error','-f','rawvideo','-pix_fmt','rgb24','-s',f'{W}x{HH}','-r','30','-i','-','-c:v','libx264','-pix_fmt','yuv420p','-crf','21','-movflags','+faststart',sys.argv[1]],stdin=subprocess.PIPE)
last=(None,None); switch=(-9,None); prev=None; want=[float(x) for x in sys.argv[2].split(',')] if len(sys.argv)>2 else []
for i in range(n):
    v=i/30; t=real(v); k=max(0,bisect_right(times,t)-1)
    if last[0]!=k:
        if last[0] is not None and F[last[0]][2]!=F[k][2]: switch=(v,last[1])
        last=(k,load(k))
    im=Image.new('RGB',(W,HH),(14,19,24)); page=last[1]
    if v-switch[0]<.4: page=Image.blend(switch[1],page,(v-switch[0])/.4)
    im.paste(page,(0,0)); lay=Image.new('RGBA',(W,HH),(0,0,0,0)); d=ImageDraw.Draw(lay)
    if F[k][2]=='k':
        shots=[('D1 before',before),('D1 after',after)] if t>=applied else [('D1, enlarged: the track no longer reaches it',before)]
        for j,(name,z) in enumerate(shots):
            y=170+j*200; im.paste(z,(14,y)); d.rectangle((13,y-1,250,y+153),outline=Y,width=3); d.text((14,y-26),name if len(name)<20 else 'D1, enlarged',font=small,fill=(30,34,40,255))
        d.rounded_rectangle((box[0]-3,box[1]-3,box[2]+3,box[3]+3),8,outline=Y,width=3) if not any(t0+x<t<t0+y for x,y in []) else None
    for tc,r in C:
        a=t-tc
        if -.2<=a<=.33:
            o=int(255*max(0,min(1,(a+.2)/.1,(.33-a)/.06))); d.rounded_rectangle((r[0]-6,r[1]-6,r[0]+r[2]+6,r[1]+r[3]+6),12,outline=(*Y,o),width=5)
        if 0<=a<=.33: x,y=mid(r); q=10+a*130; d.ellipse((x-q,y-q,x+q,y+q),outline=(*Y,int(255*(1-a/.36))),width=6)
    j=bisect_right([s for s,_ in stops],t)
    if j<len(stops):
        (ta,a),(tb,b)=stops[j-1],stops[j]; u=min(1,max(0,(t-(tb-.55))/.4)); u=u*u*(3-2*u); x,y=a[0]+(b[0]-a[0])*u,a[1]+(b[1]-a[1])*u
    else: x,y=stops[-1][1]
    d.polygon([(x+p*1.15,y+q*1.15) for p,q in ptr],fill=(255,255,255,255),outline=(0,0,0,255),width=2)
    d.rectangle((0,H,W,HH),fill=(14,19,24,255)); d.rectangle((0,H,W,H+3),fill=(*G,255))
    text=next((c for s,c in reversed(K) if s<=t+.02),K[0][1]); w=d.textlength(text,font=big); d.text(((W-w)/2,H+28),text,font=big,fill=(240,244,248,255))
    if fast[0]<=t<fast[1]: d.rounded_rectangle((W-196,18,W-18,60),10,fill=(14,19,24,235),outline=(*Y,255),width=2); d.text((W-178,28),f'Sped up {SP} times',font=small,fill=(*Y,255))
    im.paste(lay,(0,0),lay); out.stdin.write(im.tobytes())
    if any(abs(v-x)<1/60 for x in want): im.save(D/f'c_{v:.0f}.png')
out.stdin.close(); out.wait(); print(round(n/30,1),'s; captions at',[round(s-t0,1) for s,_ in K],'widest',max(big.getlength(c) for _,c in K),'fast part',round((fast[1]-fast[0]),1),'s')
