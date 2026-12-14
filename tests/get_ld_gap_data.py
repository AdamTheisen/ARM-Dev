import pandas as pd

e = pd.read_csv('ld_gap_results/suspected_events.csv')
g = pd.read_csv('ld_gap_results/all_gaps.csv')

print('\nEVENT COLUMNS:')
print(e.columns.tolist())

print('\nGAP COLUMNS:')
print(g.columns.tolist())

print('\nFIRST 5 EVENTS:')
print(e.head().to_string(index=False))

print('\nNUMERICAL STATISTICS:')
print(e.describe().round(3).to_string())

for col in ['time', 'timestamp', 'datetime']:
    if col in e.columns:
        e['year'] = pd.to_datetime(e[col]).dt.year
        print('\nCANDIDATES BY YEAR:')
        print(e.groupby('year').size().to_string())
        break
