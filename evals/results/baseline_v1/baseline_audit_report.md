# Symbolic Hospitality P&L & OTA Leak Baseline (`baseline_v1`)

## 1. Weighted Portfolio Summary

- **Portfolio Footprint:** `12` properties | `1,140` rooms | `205,200` available room-nights
- **Occupancy & RevPAR:** `76.11%` occupancy | Gross RevPAR `$190.54` -> Net RevPAR `$166.43` (`-$24.11` erosion)
- **Revenue & Take Rate:** Gross `$39,099,088.27` | Net `$34,151,148.66` | Blended Take Rate `12.65%`
- **Direct vs. OTA Net ADR Spread:** `$+32.10` / room-night
- **3-Bucket Economic Leak:** Excess OTA Distribution `$3,682,262.45` + Confirmed Parity Erosion `$328,163.34` = **`$4,010,425.79`** (plus `$6,125,695.94` OTA cancellation drag)

## 2. Channel P&L Breakdown

| Channel | Type | Share% | Cancel% | Gross ADR | Net ADR | Take% | Net Revenue $ |
|---|---|---:|---:|---:|---:|---:|---:|
| Direct Website | direct | 27.7% | 7.0% | $245.35 | $239.95 | 2.2% | $10,377,932.25 |
| Booking.com | ota | 25.5% | 21.1% | $258.37 | $210.58 | 18.5% | $8,374,372.66 |
| Expedia | ota | 16.6% | 22.9% | $262.61 | $206.15 | 21.5% | $5,339,115.03 |
| Corporate / GDS | corporate | 12.4% | 8.4% | $219.92 | $193.53 | 12.0% | $3,761,182.97 |
| Agoda | ota | 9.2% | 23.0% | $263.39 | $209.40 | 20.5% | $3,018,023.24 |
| Direct Phone / Walk-In | direct | 8.6% | 5.0% | $249.01 | $244.52 | 1.8% | $3,280,522.51 |

## 3. Property OTA Leak Decomposition

| Property | Severity | OTA Share% | Excess OTA $ | Parity Erosion $ | Total Leak $ | Parity Viol% | Worst OTA |
|---|---|---:|---:|---:|---:|---:|---|
| Azure Bay Resort (Limassol) | **CRITICAL** | 71.4% | $741,450.80 | $105,370.78 | $846,821.58 | 48.9% | Expedia |
| Solstice Beach Club (Palma) | **CRITICAL** | 72.1% | $662,731.58 | $67,581.92 | $730,313.50 | 39.8% | Agoda |
| Harborlight Grand (Barcelona) | **CRITICAL** | 62.6% | $439,540.88 | $62,258.63 | $501,799.51 | 39.1% | Expedia |
| Dalmatian Coast Resort (Dubrovnik) | **HIGH** | 54.3% | $313,547.06 | $21,129.73 | $334,676.79 | 20.7% | Expedia |
| Riviera Promenade Hotel (Nice) | **HIGH** | 47.8% | $303,267.36 | $20,444.02 | $323,711.38 | 18.1% | Agoda |
| Aegean Cliff Suites (Athens) | **HIGH** | 51.6% | $292,525.30 | $17,022.24 | $309,547.54 | 19.1% | Agoda |
| Tagus Business Tower (Lisbon) | **HIGH** | 39.3% | $266,674.58 | $10,977.91 | $277,652.49 | 10.0% | Expedia |
| Navigli Central Hotel (Milan) | **WATCH** | 38.3% | $229,285.93 | $9,330.54 | $238,616.47 | 11.1% | Expedia |
| Old Quarter House (Prague) | **HIGH** | 45.6% | $132,811.89 | $8,212.17 | $141,024.06 | 16.1% | Agoda |
| Alameda Courtyard (Valencia) | **HEALTHY** | 34.1% | $114,065.88 | $2,013.80 | $116,079.68 | 5.4% | Expedia |
| Olive Grove Sanctuary (Kyrenia) | **HEALTHY** | 31.8% | $96,887.00 | $1,536.10 | $98,423.10 | 4.4% | Agoda |
| Vinho Heritage Boutique (Porto) | **HEALTHY** | 30.8% | $89,474.19 | $2,285.50 | $91,759.69 | 5.6% | Booking.com |
