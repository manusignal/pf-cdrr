"""Draw the cursor, click highlights and captions over the recorded frames. 30 fps, original timing."""
import json, subprocess, sys
from bisect import bisect_right
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
D = Path('/Users/manusignal/Work/floor/tmp/clip4'); log = json.loads((D/'log.json').read_text())
F, K = log['frames'], log['caps']; C = [(t-.34, r) for t, r in log['clicks']]; t0, t1 = F[0][1], F[-1][1]+.5; T0=next(t for t,c in K if c.startswith('Search for'))+2.2; T1=next(t for t,c in K if 'passed. KiCad' in c)-.4; SP=8
def real(v):
    a,d=T0-t0,(T1-T0)/SP
    return t0+(v if v<a else a+(v-a)*SP if v<a+d else v+(T1-T0)-d)
times = [t for _, t in F]
W, H = Image.open(D/F[0][0]).size; W -= W % 2; BAR = 92; HH = (H+BAR)//2*2
font = ImageFont.truetype('/System/Library/Fonts/SFNS.ttf', 30); G = (184, 243, 106)
ptr = [(0,0),(0,25),(6,19.5),(10.5,29),(15,27),(10.6,17.8),(19,17.8)]
out = subprocess.Popen(['ffmpeg','-y','-loglevel','error','-f','rawvideo','-pix_fmt','rgb24','-s',f'{W}x{HH}','-r','30','-i','-','-c:v','libx264','-pix_fmt','yuv420p','-crf','21','-movflags','+faststart',sys.argv[1]], stdin=subprocess.PIPE)
centre = lambda r: (r[0]+r[2]*.5, r[1]+r[3]*.55); stops = [(t0, (W*.62, H*.55))] + [(t, centre(r)) for t, r in C]
cached = (None, None); n = int(((t1-t0)-(T1-T0)*(1-1/SP))*30)
for i in range(n):
    t = real(i/30); k = max(0, bisect_right(times, t)-1)
    if cached[0] != k: cached = (k, Image.open(D/F[k][0]).convert('RGB').crop((0, 0, W, H)))
    im = Image.new('RGB', (W, HH), (9, 12, 15)); im.paste(cached[1], (0, 0)); lay = Image.new('RGBA', (W, HH), (0,0,0,0)); d = ImageDraw.Draw(lay)
    for tc, r in C:
        a = t-tc
        if -.2 <= a <= .33:      # outline the control just before and after the click, plus an expanding ring
            o = int(255*min(1, (a+.2)/.1, (.33-a)/.06)); d.rounded_rectangle((r[0]-6, r[1]-6, r[0]+r[2]+6, r[1]+r[3]+6), 12, outline=(255, 214, 64, max(0, o)), width=5)
        if 0 <= a <= .33:
            x, y = centre(r); q = 10+a*130; d.ellipse((x-q, y-q, x+q, y+q), outline=(255, 214, 64, int(255*(1-a/.36))), width=6)
    j = bisect_right([s for s, _ in stops], t)
    if j < len(stops):
        (ta, a), (tb, b) = stops[j-1], stops[j]; u = min(1, max(0, (t-(tb-.55))/.4)); u = u*u*(3-2*u); x, y = a[0]+(b[0]-a[0])*u, a[1]+(b[1]-a[1])*u
    else: x, y = stops[-1][1]
    d.polygon([(x+p*1.15, y+q*1.15) for p, q in ptr], fill=(255,255,255,255), outline=(0,0,0,255), width=2)
    d.rectangle((0, H, W, HH), fill=(14, 19, 24, 255)); d.rectangle((0, H, W, H+3), fill=(*G, 255))
    text = next((c for s, c in reversed(K) if s <= t+.02), K[0][1])
    w = d.textlength(text, font=font); d.text(((W-w)/2, H+28), text, font=font, fill=(240, 244, 248, 255))
    if T0<=t<T1:
        sf=ImageFont.truetype('/System/Library/Fonts/SFNS.ttf',19); d.rounded_rectangle((W-196,74,W-18,116),10,fill=(14,19,24,235),outline=(255,214,64,255),width=2); d.text((W-178,84),f'Sped up {SP} times',font=sf,fill=(255,214,64,255))
    im.paste(lay, (0, 0), lay); out.stdin.write(im.tobytes())
    if len(sys.argv) > 2 and str(round(i/30, 1)) in sys.argv[2].split(',') and i % 3 == 0: im.save(D/f'check_{i/30:.1f}.png')
out.stdin.close(); out.wait(); print(n/30, 's', W, HH, 'clicks at', [round(t-t0, 1) for t, _ in C], 'widest', max(ImageDraw.Draw(Image.new('RGB',(9,9))).textlength(c, font=font) for _, c in K))
