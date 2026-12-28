# Normalization report

as-of date: 2026-12-27  |  date shifting: True  |  k: 10

## Rows in / out

| file | rows read | rows kept | rejected or removed |
|---|---|---|---|
| patients | 3539 | 3539 | 0 |
| conditions | 35874 | 35874 | 0 |
| medications | 371210 | 371144 | 66 |
| observations | 1480409 | 1479160 | 1249 |

## Rules and rows affected

| table | rule | kind | rows | why |
|---|---|---|---|---|
| medications | E7_exact_duplicate | dedup | 66 | Identical in every column to an earlier row; first copy kept. |
| medications | R2_stop_before_start | repair | 70 | STOP earlier than START; STOP set to blank (row kept). |
| medications | R5_time_of_day_dropped | repair | 371144 | Informational, applies to every timestamped row: timestamp reduced to the calendar date as written (no timezone conversion). |
| medications | R6_drug_generic_name | repair | 371144 | Informational, applies to nearly every row: drug description reduced to generic ingredient name(s); brand, strength and dose form removed. Brand/pack names that cannot be mapped to an ingredient are flagged in drug_name_type. |
| observations | E7_exact_duplicate | dedup | 1249 | Identical in every column to an earlier row; first copy kept. |
| observations | R3_unit_converted | convert | 14650 | Lab value converted to the canonical unit (e.g. g/dL -> g/L, mmol/mol -> % HbA1c). |
| observations | R4_unit_alias | convert | 30 | Unit spelling normalised ([iU]/L -> U/L); value unchanged. |
| observations | R5_time_of_day_dropped | repair | 1479160 | Informational, applies to every timestamped row: timestamp reduced to the calendar date as written (no timezone conversion). |
