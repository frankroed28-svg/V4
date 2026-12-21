import sys, glob, zipfile, io, csv, datetime as dt, json
# ORB as in day-trader-skill: 15-min range (3x5m), entry on first 5m CLOSE above range high,
# stop = range midpoint, target = R multiple, flat at session end, long only, 1 trade/day.
def load(sym, d):
    rows=[]
    for z in sorted(glob.glob(f"{d}/{sym}-5m-*.zip")):
        with zipfile.ZipFile(z) as zf:
            for n in zf.namelist():
                for r in csv.reader(io.TextIOWrapper(zf.open(n))):
                    if not r[0].isdigit(): continue
                    t=int(r[0]); t = t//1000 if t>1e14 else t  # us vs ms
                    rows.append((t//1000, float(r[1]),float(r[2]),float(r[3]),float(r[4]),float(r[5])))
    rows.sort(); return rows
def run(rows, open_h, open_m, R, fee, sess_min=390, last_entry_min=360, side="long"):
    days={}
    for b in rows:
        t=dt.datetime.utcfromtimestamp(b[0]); 
        start=t.replace(hour=open_h,minute=open_m,second=0)
        if t<start: start-=dt.timedelta(days=1)
        m=(t-start).total_seconds()/60
        if m<sess_min: days.setdefault(start.date(),[]).append((m,b))
    res=[]
    for day,bars in sorted(days.items()):
        orb=[b for m,b in bars if m<15]
        if len(orb)<3: continue
        hi=max(b[2] for b in orb); lo=min(b[3] for b in orb); mid=(hi+lo)/2
        pos=None
        for m,b in bars:
            if m<15: continue
            if pos is None:
                if m+5>last_entry_min: break
                trig = b[4]>hi if side=="long" else b[4]<lo
                if trig:
                    e=b[4]; stop = mid
                    risk=abs(e-stop)
                    if risk/e<0.0005: break
                    tgt = e+R*risk if side=="long" else e-R*risk
                    pos=(e,stop,tgt,risk)
                continue
            e,stop,tgt,risk=pos
            if side=="long":
                if b[3]<=stop: x=min(stop,b[1]); break
                if b[2]>=tgt: x=tgt; break
            else:
                if b[2]>=stop: x=max(stop,b[1]); break
                if b[3]<=tgt: x=tgt; break
        else:
            if pos: x=bars[-1][1][4]
        if pos is None: continue
        e,stop,tgt,risk=pos
        g=(x-e) if side=="long" else (e-x)
        pct=g/e - 2*fee
        res.append((day,pct,g/risk - 2*fee*e/risk))
    return res
def stats(res, risk_pct=0.01, start=1000):
    if not res: return dict(n=0)
    w=[r for r in res if r[1]>0]; gp=sum(r[1] for r in w); gl=-sum(r[1] for r in res if r[1]<=0)
    eq=start; peak=start; dd=0
    for r in res:
        eq*= (1+risk_pct*r[2]); peak=max(peak,eq); dd=max(dd,1-eq/peak)
    return dict(n=len(res), win=round(100*len(w)/len(res),1), pf=round(gp/gl,2) if gl else None,
                avgR=round(sum(r[2] for r in res)/len(res),3), end=round(eq), maxdd=round(100*dd,1))
if __name__=="__main__":
    d=sys.argv[1]; out={}
    for sym in ["BTCUSDT","ETHUSDT"]:
        rows=load(sym,d); print(sym,len(rows),"bars", dt.datetime.utcfromtimestamp(rows[0][0]), dt.datetime.utcfromtimestamp(rows[-1][0]))
        for oname,(h,mn) in {"00:00 UTC":(0,0),"13:30 UTC (US-åbning)":(13,30)}.items():
            for R in [1,2]:
                for fee in [0.0,0.001]:
                    res=run(rows,h,mn,R,fee)
                    s=stats(res); 
                    yrs={}
                    for r in res: yrs.setdefault(r[0].year,[]).append(r)
                    s["per_aar"]={y:stats(v)["avgR"] for y,v in yrs.items()}
                    key=f"{sym} | åbning {oname} | mål {R}R | gebyr {fee*100:.1f}%/vej"
                    out[key]=s; print(key,s)
    json.dump(out,open(sys.argv[2],"w"),indent=1,ensure_ascii=False,default=str)
