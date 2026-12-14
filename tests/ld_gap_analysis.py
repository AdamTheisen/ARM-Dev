#!/usr/bin/env python3
"""Historical ARM LD/LDQUANTS gap screening. Times are UTC; no data correction."""
import argparse
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
import hashlib
import json
from pathlib import Path
import re
import os
import numpy as np
import pandas as pd

SITES = ['ena','sgp','bnf','dst','hou']
VERSION = '1'

def inventory(folder, start, end):
    groups = defaultdict(list)
    for p in folder.iterdir():
        m = re.search(r'\.(\d{8})\.\d{6}\.(?:nc|cdf|nc4)$', p.name)
        if p.is_file() and p.name.startswith(folder.name+'.') and m:
            day = m[1]
            if (not start or day >= start) and (not end or day <= end):
                groups[day[:6]].append(str(p))
    return {k: sorted(v) for k,v in groups.items()}

def discover(root, sites):
    for site in sites:
        for b in sorted((root/site).glob(f'{site}ld*.b1')):
            m = re.fullmatch(site+r'ld([A-Z]\d+)\.b1', b.name)
            if m and b.is_dir():
                c = b.parent/f'{site}ldquants{m[1]}.c1'
                if c.is_dir():
                    yield site, m[1], b, c

def resolve_duplicates(df, label):
    df = df.sort_index(kind='stable').copy()
    if 'duplicate_extra' not in df:
        df['duplicate_extra'] = 0
    if 'duplicate_conflict' not in df:
        df['duplicate_conflict'] = False
    df['duplicate_extra'] = df['duplicate_extra'].fillna(0).astype(int)
    df['duplicate_conflict'] = df['duplicate_conflict'].fillna(False).astype(bool)
    if not df.index.has_duplicates:
        return df
    dup = df.loc[df.index.duplicated(keep=False)]
    compare = [c for c in df if c not in ('duplicate_extra', 'duplicate_conflict')]
    measurements = [c for c in compare if pd.api.types.is_float_dtype(df[c])]
    keep = df.loc[~df.index.duplicated(keep='first')].copy()
    for t, g in dup.groupby(level=0, sort=False):
        conflict = bool(g['duplicate_conflict'].any() or
                        g[compare].nunique(dropna=False).gt(1).any())
        keep.loc[t, 'duplicate_extra'] = int(g['duplicate_extra'].sum()) + len(g) - 1
        keep.loc[t, 'duplicate_conflict'] = conflict
        if conflict:
            keep.loc[t, measurements] = np.nan
    print(f'{label}: removed {len(df)-len(keep)} duplicate rows; '
          f'{int(keep.duplicate_conflict.sum())} conflicting timestamps', flush=True)
    return keep

def read_chunk(job):
    import act
    import dask
    from netCDF4 import Dataset
    stream, month, files, kind, cache, refresh, no_dqr = job
    variables = ['precip_rate','number_detected_particles','weather_code','laserband_amplitude','sensor_temperature','sensor_voltage','heating_current'] if kind=='b' else ['rain_rate','liquid_water_content']
    signature = [(f,os.stat(f).st_size,os.stat(f).st_mtime_ns) for f in files]
    key = hashlib.sha256(json.dumps([VERSION,str(getattr(act,'__version__','unknown')),signature,no_dqr]).encode()).hexdigest()[:20]
    target = Path(cache)/f'{stream}.{month}.{key}.parquet'
    if target.exists() and not refresh:
        return stream, month, kind, str(target)
    # Keep only variables present in the first file. Fail explicitly on schema changes.
    with Dataset(files[0]) as nc:
        selected = [v for v in variables if v in nc.variables]
        keep = [v for v in ['time','base_time','time_offset'] if v in nc.variables]
        for v in selected:
            keep.append(v)
            keep.extend(q for q in set(['qc_'+v]+str(getattr(nc[v],'ancillary_variables','')).split()) if q in nc.variables)
    if variables[0] not in selected:
        raise ValueError(f'{stream} {month}: missing {variables[0]}')
    with dask.config.set(scheduler='synchronous'):
        with act.io.arm.read_arm_netcdf(files, keep_variables=keep, cleanup_qc=False, parallel=False, use_cftime=False, combine='nested', concat_dim='time') as opened:
            ds = opened.load()
        ds = ds.sortby('time')
        t = pd.DatetimeIndex(ds.time.values)
        ds.attrs['datastream'] = stream
        ds.clean.cleanup()
        def mask(v):
            return np.asarray(ds.qcfilter.get_masked_data(v, rm_assessments=['Bad','Indeterminate'], return_mask_only=True),dtype=bool)
        out = pd.DataFrame(index=t.rename('time'))
        for v in selected:
            raw = np.asarray(ds[v].values,dtype=float)
            raw[raw == -9999] = np.nan
            out[v] = raw
            out[v+'_embedded_bad'] = mask(v)
        if not no_dqr:
            ds = act.qc.arm.add_dqr_to_qc(ds, variable=selected, cleanup_qc=False)
        for v in selected:
            bad = mask(v)
            out[v+'_qc_bad'] = bad
            out[v+'_dqr_added_exclusion'] = bad & ~out[v+'_embedded_bad']
            out[v+'_clean'] = out[v].where(~bad)
        out['dqr_requested'] = not no_dqr
    out = resolve_duplicates(out, f'{stream} {month}')
    tmp = target.with_suffix('.tmp')
    out.to_parquet(tmp,compression='zstd')
    tmp.replace(target)
    return stream, month, kind, str(target)

def screen(b,c,args):
    b=resolve_duplicates(b, 'LD cross-month')
    c=resolve_duplicates(c, 'LDQUANTS cross-month')
    for label, frame in [('LD', b), ('LDQUANTS', c)]:
        print(f'{label}: {frame.duplicate_extra.sum()} extra duplicate rows; '
              f'{frame.duplicate_conflict.sum()} conflicting timestamps', flush=True)
    c=c.rename(columns={'duplicate_extra':'vap_duplicate_extra',
                        'duplicate_conflict':'vap_duplicate_conflict'})
    b['previous_time']=b.index.to_series().shift()
    b['elapsed_min']=b.index.to_series().diff().dt.total_seconds()/60
    b['previous_rate']=b.precip_rate.shift()
    b['next_rate']=b.precip_rate.shift(-1)
    b['previous_count']=b.get('number_detected_particles',pd.Series(np.nan,index=b.index)).shift()
    b['next_count']=b.get('number_detected_particles',pd.Series(np.nan,index=b.index)).shift(-1)
    c['vap_present']=True
    c=c.rename(columns={'dqr_requested':'vap_dqr_requested'})
    lo=max(b.index.min(),c.index.min()); hi=min(b.index.max(),c.index.max())
    if lo>hi: return pd.DataFrame(),pd.DataFrame(),{}
    d=b.loc[lo:hi].join(c,how='left')
    d['vap_present']=d.vap_present.eq(True)
    d['gap']=d.elapsed_min.gt(1.5)
    d['wet']=d.precip_rate.ge(args.min_rate)
    d['paired']=d.wet & d.rain_rate.gt(0)
    d['paired_clean']=d.precip_rate_clean.ge(args.min_rate)&d.rain_rate_clean.gt(0)
    d['ratio']=d.rain_rate.div(d.precip_rate.where(d.paired))
    d['normalized_ratio']=d.ratio.div(d.elapsed_min.where(d.elapsed_min.gt(0)))
    d['normalized_rate']=d.rain_rate.div(d.elapsed_min.where(d.elapsed_min.gt(0)))
    d['candidate']=d.gap & d.paired & d.ratio.gt(2) & d.normalized_ratio.sub(1).abs().le(args.tolerance)
    d['candidate_clean']=d.candidate & d.paired_clean
    if 'number_detected_particles' in d:
        d['normalized_count']=d.number_detected_particles.div(d.elapsed_min.where(d.elapsed_min.gt(0)))
    d['vap_nominal_mm']=d.rain_rate/60
    gaps=d.loc[d.gap].copy()
    controls=d.loc[d.elapsed_min.between(.99,1.01)&d.paired_clean,['precip_rate','rain_rate','ratio']]
    # Plot samples only, not used for counts/statistics.
    controls=controls.sample(min(len(controls),args.control_sample),random_state=42)
    stats=dict(start=str(lo),end=str(hi),ld_records=len(d),matched_records=int(d.vap_present.sum()),gaps=len(gaps),wet_gaps=int(gaps.wet.sum()),paired_wet_gaps=int(gaps.paired.sum()),clean_paired_wet_gaps=int(gaps.paired_clean.sum()),candidates=int(gaps.candidate.sum()),clean_candidates=int(gaps.candidate_clean.sum()),candidate_nominal_vap_mm=float(gaps.loc[gaps.candidate_clean,'vap_nominal_mm'].sum()),max_candidate_rate=float(gaps.loc[gaps.candidate_clean,'rain_rate'].max()))
    stats['candidate_pct_clean_paired_gaps']=100*stats['clean_candidates']/stats['clean_paired_wet_gaps'] if stats['clean_paired_wet_gaps'] else np.nan
    return gaps,controls,stats

def plots(events,controls,out):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    if events.empty: return
    e=events[events.paired_clean]
    fig,ax=plt.subplots(figsize=(9,7))
    for name,g in e.groupby('stream'):
        ax.scatter(g.elapsed_min,g.ratio,s=14,alpha=.55,label=name)
    if len(e):
        x=np.geomspace(1,max(2,e.elapsed_min.max()),200); ax.plot(x,x,'k--',label='Extended accumulation hypothesis'); ax.axhline(1,color='gray',ls=':'); ax.set(xscale='log',yscale='log')
    ax.set(xlabel='Elapsed time between LD records (min)',ylabel='LDQUANTS / LD rain rate',title='QC-screened precipitation gaps'); ax.legend(fontsize=8); fig.tight_layout(); fig.savefig(out/'gap_ratio.png',dpi=180); plt.close(fig)
    fig,ax=plt.subplots(figsize=(9,7))
    if len(controls): ax.scatter(controls.precip_rate,controls.rain_rate,s=5,alpha=.1,label='Continuous controls (sample)')
    if len(e):
        ax.scatter(e.precip_rate,e.rain_rate,s=15,alpha=.5,label='Gap: original'); ax.scatter(e.precip_rate,e.normalized_rate,s=15,alpha=.5,label='Gap: hypothetical normalization')
        mx=max(e.precip_rate.max(),e.rain_rate.max(),1); ax.plot([.001,mx],[.001,mx],'k--')
    ax.set(xscale='log',yscale='log',xlabel='LD rain rate (mm/h)',ylabel='LDQUANTS rain rate (mm/h)',title='Rain-rate comparison'); ax.legend(); fig.tight_layout(); fig.savefig(out/'rain_rate_comparison.png',dpi=180); plt.close(fig)
    fig,ax=plt.subplots(figsize=(10,5)); bins=[1.5,5,10,30,60,360,np.inf]; labels=['<5','5–<10','10–<30','30–<60','60–<360','360+']; g=events.copy(); g['duration']=pd.cut(g.elapsed_min,bins,right=False,labels=labels); pd.crosstab(g.stream,g.duration).reindex(columns=labels,fill_value=0).plot.bar(stacked=True,ax=ax); ax.set(ylabel='Number of gaps',title='Gap duration by datastream (minutes)'); fig.tight_layout(); fig.savefig(out/'gap_frequency.png',dpi=180); plt.close(fig)
    fig,ax=plt.subplots(figsize=(11,5))
    for i,(name,g) in enumerate(events.groupby('stream')):
        ax.scatter(g.index,np.full(len(g),i),s=5,alpha=.2,color='gray'); q=g[g.candidate_clean]; ax.scatter(q.index,np.full(len(q),i),s=20,label=name)
    ax.set_yticks(range(events.stream.nunique()),sorted(events.stream.unique())); ax.set_title('Historical gaps (gray) and QC-screened candidates (colored)'); fig.tight_layout(); fig.savefig(out/'event_timeline.png',dpi=180); plt.close(fig)

def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--root',type=Path,default=Path('/data/archive')); p.add_argument('--sites',nargs='+',default=SITES,type=str.lower); p.add_argument('--start',help='YYYYMMDD inclusive'); p.add_argument('--end',help='YYYYMMDD inclusive'); p.add_argument('--workers',type=int,default=min(4,os.cpu_count() or 1)); p.add_argument('--output',type=Path,default=Path('ld_gap_results')); p.add_argument('--refresh',action='store_true',help='Re-read archive and refresh DQRs'); dqr=p.add_mutually_exclusive_group(); dqr.add_argument('--dqr',dest='no_dqr',action='store_false',help='Retrieve and apply machine-readable ARM DQRs (requires web service access)'); dqr.add_argument('--no-dqr',dest='no_dqr',action='store_true',help='Apply embedded ARM QC only (default)'); p.set_defaults(no_dqr=True); p.add_argument('--min-rate',type=float,default=.1); p.add_argument('--tolerance',type=float,default=.25); p.add_argument('--control-sample',type=int,default=20000); args=p.parse_args()
    if args.min_rate<=0 or args.tolerance<0 or args.workers<1: p.error('Invalid screening parameters')
    print('QC mode: embedded ARM QC only; DQRs not retrieved' if args.no_dqr else 'QC mode: embedded ARM QC plus machine-readable DQRs', flush=True)
    args.output.mkdir(parents=True,exist_ok=True); cache=args.output/'cache'; cache.mkdir(exist_ok=True)
    pairs=[]; jobs=[]
    for site,fac,b,c in discover(args.root,args.sites):
        bi=inventory(b,args.start,args.end); ci=inventory(c,args.start,args.end)
        if not bi or not ci: continue
        # Preserve all LD months, including months with no VAP files, for gap detection.
        pairs.append((site,fac,b.name,c.name))
        for kind,stream,groups in [('b',b.name,bi),('c',c.name,ci)]:
            for month,files in groups.items(): jobs.append((stream,month,files,kind,str(cache),args.refresh,args.no_dqr))
    if not jobs: p.error('No matching LD/LDQUANTS files found')
    print(f'{len(pairs)} pairs, {len(jobs)} monthly chunks, {args.workers} workers',flush=True)
    from concurrent.futures import as_completed
    results=defaultdict(list)
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        futures={pool.submit(read_chunk,j):j for j in jobs}
        for i,f in enumerate(as_completed(futures),1):
            stream,month,kind,path=f.result(); results[stream].append(path); print(f'[{i}/{len(jobs)}] {stream} {month}',flush=True)
    events=[]; controls=[]; summary=[]
    for site,fac,b,c in pairs:
        frames=lambda s: pd.concat([pd.read_parquet(f) for f in sorted(results[s])]).sort_index()
        e,k,s=screen(frames(b),frames(c),args)
        if not s: continue
        e['stream']=b; e['site']=site; e['facility']=fac; k['stream']=b
        events.append(e); controls.append(k); summary.append(dict(site=site,facility=fac,stream=b,**s))
    if not summary: raise SystemExit('No overlapping data')
    e=pd.concat(events); k=pd.concat(controls); pd.DataFrame(summary).to_csv(args.output/'summary.csv',index=False); e.to_csv(args.output/'all_gaps.csv'); e[e.candidate].to_csv(args.output/'suspected_events.csv'); plots(e,k,args.output)
    (args.output/'run_config.json').write_text(json.dumps(vars(args),default=str,indent=2))
    print(pd.DataFrame(summary).to_string(index=False)); print('Results:',args.output)

if __name__=='__main__': main()

