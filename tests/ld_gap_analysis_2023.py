import pandas as pd
import numpy as np

g = pd.read_csv(
    'ld_gap_results/all_gaps.csv',
    parse_dates=['time']
)

g['year'] = g.time.dt.year

p = g[g.paired_clean].copy()
c = p[p.candidate_clean].copy()

# Annual occurrence statistics
annual = g.groupby('year').agg(
    gaps=('gap', 'sum'),
    wet=('wet', 'sum'),
    paired=('paired_clean', 'sum'),
    candidates=('candidate_clean', 'sum')
)

annual['pct'] = (
    100 * annual.candidates /
    annual.paired.replace(0, np.nan)
)

print('\nANNUAL STATISTICS')
print(annual.round(1).to_string())

# Statistics by gap duration
bins = [1.5, 2.5, 5.5, 10.5, 30.5,
        60.5, 360.5, np.inf]

p['duration'] = pd.cut(
    p.elapsed_min, bins=bins
)

duration = p.groupby(
    'duration', observed=True
).agg(
    events=('ratio', 'size'),
    candidates=('candidate_clean', 'sum'),
    median_ratio=('ratio', 'median'),
    normalized_ratio=('normalized_ratio', 'median')
)

duration['pct'] = (
    100 * duration.candidates /
    duration.events
)

print('\nGAP DURATION STATISTICS')
print(duration.round(2).to_string())

# Compare agreement across ALL paired wet gaps
print('\nRAIN RATE AGREEMENT')

for label, d in [
    ('All paired wet gaps', p),
    ('Candidates', c),
    ('Noncandidates', p[~p.candidate_clean])
]:
    print('\n', label, 'N =', len(d))

    for var in ['rain_rate', 'normalized_rate']:
        error = d[var] - d.precip_rate

        print(
            var,
            'Bias:', round(error.mean(), 3),
            'MAE:', round(error.abs().mean(), 3),
            'RMSE:', round(
                np.sqrt((error**2).mean()), 3
            )
        )

    print('Median ratio:',
          round(d.ratio.median(), 3))

    print('Median normalized ratio:',
          round(d.normalized_ratio.median(), 3))

# Independent particle count comparison
print('\nPARTICLE COUNT STATISTICS')

cols = [
    'previous_count',
    'number_detected_particles',
    'normalized_count',
    'next_count'
]

for label, d in [
    ('Candidates', c),
    ('Noncandidates', p[~p.candidate_clean])
]:
    print('\n', label)
    print(d[cols].describe().round(1).to_string())

# Largest events
cols = [
    'time', 'elapsed_min', 'precip_rate',
    'rain_rate', 'ratio', 'normalized_ratio',
    'normalized_rate', 'number_detected_particles',
    'normalized_count'
]

print('\nTOP 15 RAIN RATE EVENTS')
print(
    c.nlargest(15, 'rain_rate')[cols]
    .round(3).to_string(index=False)
)

print('\nTOP 15 LONGEST ACCUMULATION EVENTS')
print(
    c.nlargest(15, 'elapsed_min')[cols]
    .round(3).to_string(index=False)
)

# Monthly distribution during 2023
d = g[g.year == 2023].copy()
d['month'] = d.time.dt.month

monthly = d.groupby('month').agg(
    gaps=('gap', 'sum'),
    paired=('paired_clean', 'sum'),
    candidates=('candidate_clean', 'sum')
)

monthly['pct'] = (
    100 * monthly.candidates /
    monthly.paired.replace(0, np.nan)
)

print('\n2023 MONTHLY STATISTICS')
print(monthly.round(1).to_string())
