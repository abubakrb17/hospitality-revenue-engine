# Counterfactual Direct-Shift Yield & Margin Guardrails (`yield_v1`)

## 1. Scenario Comparison Matrix

| Scenario | Portfolio Status | Approved Props | Shift Profit $ | Cannib Loss $ | Parity Recovery $ | Total Net Gain $ | Net RevPAR Lift |
|---|---|---:|---:|---:|---:|---:|---:|
| Fenced Member Direct-Shift (25% shift, 8% promo, 10% cannib, 50% parity) | **READY_TO_EXECUTE** | 12/12 | $333,250.97 | -$83,023.45 | $98,583.98 | **$431,834.95** | +$2.10 |
| Semi-Fenced Direct Promo (25% shift, 8% promo, 25% cannib, 50% parity) | **READY_TO_EXECUTE** | 9/12 | $223,665.27 | -$159,243.74 | $99,170.47 | **$322,835.73** | +$1.57 |
| Unfenced Public Promo (20% shift, 10% promo, 60% cannib, 50% parity) | **HALTED_MARGIN_GUARDRAILS** | 0/12 | $0.00 | -$0.00 | $131,445.32 | **$131,445.32** | +$0.64 |
| Over-Discounted Kill-Switch (25% shift, 18% promo, 10% cannib, 0% parity) | **HALTED_MARGIN_GUARDRAILS** | 0/12 | $0.00 | -$0.00 | $0.00 | **$0.00** | +$0.00 |

## 2. Selective Property Routing (`semi_fenced_selective` — 25% Cannibalization)

| Property | Tier | Decision | Raw Shift $ | Cannib $ | Approved Shift $ | Parity Rec $ | Net RevPAR Lift | Flags |
|---|---|---|---:|---:|---:|---:|---:|---|
| Azure Bay Resort (Limassol) | Resort | **APPROVED_WITH_WARNINGS** | $84,553.92 | -$19,178.22 | $65,375.71 | $31,623.19 | +$3.85 | FIX_PARITY_BEFORE_PROMO |
| Solstice Beach Club (Palma) | Resort | **APPROVED_WITH_WARNINGS** | $75,556.46 | -$17,205.32 | $58,351.14 | $20,283.27 | +$3.64 | FIX_PARITY_BEFORE_PROMO |
| Harborlight Grand (Barcelona) | Urban | **APPROVED_WITH_WARNINGS** | $49,744.01 | -$16,117.44 | $33,626.58 | $18,710.91 | +$2.64 | FIX_PARITY_BEFORE_PROMO |
| Dalmatian Coast Resort (Dubrovnik) | Resort | **APPROVED** | $35,345.08 | -$18,718.34 | $16,626.75 | $6,354.77 | +$1.42 | - |
| Aegean Cliff Suites (Athens) | Resort | **APPROVED** | $32,877.64 | -$18,278.43 | $14,599.20 | $5,122.17 | +$1.15 | - |
| Riviera Promenade Hotel (Nice) | Urban | **APPROVED** | $34,233.78 | -$20,757.86 | $13,475.92 | $6,147.01 | +$1.09 | - |
| Tagus Business Tower (Lisbon) | Urban | **APPROVED** | $29,883.46 | -$19,948.72 | $9,934.74 | $3,305.11 | +$0.57 | - |
| Navigli Central Hotel (Milan) | Urban | **APPROVED** | $25,753.58 | -$18,323.92 | $7,429.66 | $2,807.98 | +$0.54 | - |
| Old Quarter House (Prague) | Boutique | **APPROVED** | $14,961.07 | -$10,715.49 | $4,245.57 | $2,470.12 | +$0.57 | - |
| Vinho Heritage Boutique (Porto) | Boutique | **REJECTED** | $9,978.95 | -$15,137.57 | $0.00 | $918.23 | +$0.09 | CANNIBALIZATION_WIPES_OUT_LIFT |
| Alameda Courtyard (Valencia) | Boutique | **REJECTED** | $12,642.30 | -$16,809.09 | $0.00 | $809.95 | +$0.06 | CANNIBALIZATION_WIPES_OUT_LIFT |
| Olive Grove Sanctuary (Kyrenia) | Boutique | **REJECTED** | $10,744.18 | -$16,368.22 | $0.00 | $617.76 | +$0.06 | CANNIBALIZATION_WIPES_OUT_LIFT |
