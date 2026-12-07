# NSE trading holidays

`nse_2026.csv` — 16 weekday trading holidays for the NSE equity segment, calendar year 2026.
Source: Zerodha's market holiday calendar (fetched 2026-12-02), because the NSE circular FAOP71777.pdf timed out.
Cross-checked against stored price data: 2026-01-15 (ad-hoc election holiday) shows only vendor placeholder bars.
Status: PROVISIONAL until re-checked against the official NSE circular. Weekend holidays (15 Feb, 21 Mar, 15 Aug,
8 Nov Muhurat session) are not listed because they are not weekday sessions.

2027: NSE had not published its list as of 2 Dec 2026. Do not load a third-party guess; `manage.py data_quality`
warns when the table stops covering the coming weeks.

Load with: `python manage.py load_holidays data/holidays/nse_2026.csv --replace-year 2026`
