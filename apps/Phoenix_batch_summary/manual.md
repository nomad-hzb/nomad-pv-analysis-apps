## What this app is for

One page per batch for the Phoenix project: what each sub-batch varied, the samples, and how
the JV results came out per sub-batch (boxplots of Voc, Jsc, FF and PCE, and the JV curves of
the best device of each sub-batch). Based on the prototype "JV-dashboard v0.1" by Amran
Al-Ashouri.

## Data it needs

- A batch entry (`HySprint_Batch`) whose samples are listed in it.
- The sample entries (`HySprint_Sample`) in the same NOMAD project (upload) as the batch
  entry. Each sample's **description** is the variation of its sub-batch. The sub-batch is
  read from the sample ID: `HZB_KP_44_B_C-21` is sub-batch **B**, sample 21.
- JV measurements (`HySprint_JVmeasurement`) that reference those sample entries, in any
  project. The measurement label comes from the file name, the part between the sample ID and
  `.jv`: `L.1`, `l1`, `l_1`, `light1` are light measurement 1; `D.1`, `dark1` are dark.

If the same batch was uploaded to several projects, the app reads samples and variations from
one project only, so that copies do not mix.

## Step by step

1. The batch list starts with the batches in projects shared with the NOMAD group
   **SE-APET Ulteon** ("Filter by group"). Choose **All batches** or another of your groups
   to see others. If you are not in that group, the list shows all batches and says so.
   **Show JV only** narrows the list to batches with JV measurements; **Search Batch**
   searches the list that is shown.
2. Pick one batch and click **Load Data**. **Load demo data** shows a real example batch
   (HZB_KP_44_A) without asking NOMAD.
3. **NOMAD project**: if the batch is in several projects, the app takes one shared with the
   group (all of them count if none is), the one with the most JV measurements, then the
   newest. Pick another one here to read the batch from it.
4. Each of the two JV panels has its own settings:
   - **Measurement**: which JV measurement of each sample is used, for samples measured
     several times. The list shows each light measurement found, named as written in the file
     names, with the number of samples (e.g. `L.1 (10 samples)`, several spellings as
     `L.1 / l1`). The first one is the default; **All light measurements** uses every one.
     Other labels (e.g. `px3`) count only under All.
   - **Sub-batches**: a comma-separated list (e.g. `A, B, J`, then Enter) plots only those.
     Empty: all. Names that are not sub-batches with JV data, or that have no scans left after
     the measurement choice and the Filter, are pointed out in red.
5. **Filter …** (JV performance panel) opens a window with min and max for Voc, Jsc, FF and
   PCE. An empty field means no limit; limits are inclusive (a scan exactly at the limit
   stays). **Apply** uses them, **Clear all** empties the fields, **Cancel** closes the
   window. The Filter applies to both panels and to the best PCE per sample; a scan outside it
   cannot become a best curve. The line above each panel says how many scans each limit
   removed. Loading a batch starts without a Filter; choosing another NOMAD project keeps it.
6. **PNG** and **SVG** download the panel as shown, for slides: drawn again at a fixed size
   (performance 1800 × 1250, curves 1700 × 1000 pixels, PNG at double resolution), with
   larger text and thicker lines and points, a title (batch, project, measurement, Filter,
   sub-batches, number of scans) and, below the plot, the variation of each shown sub-batch.
   SVG stays sharp when scaled (PowerPoint: Insert → Pictures).
7. The **colour wheel** next to SVG chooses one of six palettes for both panels and the
   downloads: Standard, Mellow, Warm, Dark (white scan dots), High contrast (Okabe-Ito,
   readable with colour-vision deficiency) and Light.

Changing a setting does not read NOMAD again.

## What the results mean

| Shown | Meaning |
|---|---|
| Usable scans | Illuminated scans with PCE > 0, 0 < FF ≤ 100 % and Voc > 0. Dark scans (cell name with "dark", a light intensity of 0, or a dark label such as D.1 in the file name) and dead pixels are always left out |
| Voc | Open-circuit voltage in V, as stored in NOMAD |
| Jsc | Short-circuit current density in mA/cm², **shown positive** (JV Analysis shows it negative; positive is what the Phoenix group asked for) |
| FF | Fill factor in %: NOMAD stores a fraction, multiplied by 100 |
| PCE | Power conversion efficiency in %, as stored in NOMAD |
| JV performance | One box per sub-batch and parameter, every scan as a point; the box shows the quartiles (linear method) and the mean, whiskers as Plotly draws them |
| Independent variables | Each sub-batch, its variation (the sample description) and its sample numbers |
| Samples | NOMAD ID, number of JV scans (all scans, also dark and dead ones), best PCE: the highest usable scan with the measurement and Filter of the JV performance panel, all sub-batches; "–" when there is none |
| JV curves | Per sub-batch the device (sample and cell) with the highest PCE, both scan directions of that measurement: reverse solid with dots, forward dashed with crosses and lighter. The scan direction is NOMAD's `scan_direction` where the entry has it, otherwise read from the cell name (`a_for`, `b_rev`); a name without one counts as reverse |
| Status line | Number of samples, the JV files per label (dark ones listed as not used) and how many projects hold the batch |

## Writes to NOMAD

Nothing. The app only reads.

## Known limitations

- Planned in the prototype, not built yet: the cell architecture picture with the varied layer
  highlighted, Goal and Conclusion boxes, EQE, and PL spectra and images (PLQY, iVoc, Eg).
- The batch is chosen in the list; a link with the batch in the address (the prototype's wiki
  link) is not supported.
- The NOMAD time stamps cannot order measurements (they are the processing time of the upload),
  so measurement rounds come only from the file labels.
- The downloads are drawn by plotly.js in your browser. If the page has not loaded it yet, it
  comes from the Plotly CDN (cdn.plot.ly), so it needs internet access once.
