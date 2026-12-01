# US Electric Utility Landscape (v4)

A simple map for finding smart-meter (AMI) customers. Each utility is one territory shape, coloured by how far along its AMI rollout is.

**Open it:** double-click `US-Utility-Map.html`. All data is inside the file (about 5 MB), so no server is needed. Internet is only needed for the map tiles and libraries.

## How to use
1. **Look** at the map. Switch **Colour by** at the top of the map:
   - *AMI penetration*: share of meters that are smart (darker blue = more AMI).
   - *ICP segment*: where a sale is most likely.
2. **Hover** a territory for name, AMI %, meters and segment.
3. **Click** an area for the utility card. If territories overlap, pick one from the short list.
4. **Narrow down** with the search box, the state menu and the Segment, Size and Ownership chips (click to toggle; combine freely). **Reset** clears all of them. The four tiles above the map follow the filters.
5. **List** tab: the same filtered utilities as a table (click a header to sort, click a row to zoom and open its card). **Export CSV** saves it.
6. The **i** button next to the title lists the sources and caveats. Buttons on the map zoom to the contiguous US, Alaska, Hawaii and Puerto Rico.

## ICP segments (estimated; thresholds in `CONFIG` in the HTML and in `build_data.py`)
| Segment | Rule |
|---|---|
| Greenfield | AMI < 20% and AMR + manual meters >= 50% |
| Refresh due | AMI >= 80% and AMI first passed 50% in 2014 or earlier (or a DOE SGIG AMI grant) |
| Mid-rollout | AMI 20-80% |
| Recent AMI | AMI >= 80% and AMI first passed 50% after 2014 |
| No data | short-form filer or no meter data |

Size bands (total meters): Small < 50k, Mid 50k-500k, Large 500k+.

## Rebuild each year
```
pip3 install pandas openpyxl xlrd shapely rapidfuzz pyarrow
python3 build_data.py            # downloads EIA-861 + HIFLD, validates, re-embeds the data in the HTML
python3 build_data.py --offline  # reuse files already in ./cache
```
Keep `build_data.py`, `US-Utility-Map.html`, `notes.csv` and `sgig_manual_matches.csv` together. The build writes `build_report.txt`
(including the validation result and counts per segment).

## notes.csv (optional)
If a row has `ami_generation` = `AMI 2.0`, the card shows an "AMI 2.0 (confirmed)" badge. Other columns are kept for your own records.
