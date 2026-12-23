# Omics Studio tutorial

Omics Studio puts the lab's genomics data on one server page: **Genome Canvas** (genome browser, with **GREAT**
region set enrichment and **AlphaGenome** predictions), **Omics Canvas** — the **spatial viewer**, the **single-cell viewer** and the **Perturb viewer** —
and **Omics Workbench** for downloads and pipelines ([section 9](#9-omics-workbench-downloads-and-pipelines)). Each works in the browser and in a Mac app. This guide
shows every module with screenshots of public data (10x Genomics Visium human heart and PBMC 3k, CELLxGENE human arterial
atlas and mouse SMC time course, IGVF HCASMC CRISPR screens, UCSC hg38 annotation tracks, ENCODE MYB ChIP-seq peaks).

- [1. Getting started](#1-getting-started)
- [2. Genome Canvas](#2-genome-canvas)
- [3. Spatial viewer](#3-spatial-viewer)
- [4. Single-cell viewer](#4-single-cell-viewer)
- [5. Perturb viewer](#5-perturb-viewer)
- [6. Shared data](#6-shared-data)
- [7. Adding and managing data](#7-adding-and-managing-data)
- [8. Mac apps](#8-mac-apps)
- [9. Omics Workbench: downloads and pipelines](#9-omics-workbench-downloads-and-pipelines)
- [10. Tips](#10-tips)

## 1. Getting started

Open **http://171.65.68.140:8892** (THOR). From outside Stanford, connect to the Stanford VPN first.

**Sign in** first — any page sends you to the sign-in page and back to that page afterwards:

![Sign-in page](images/sign-in.png)

- **THOR account**: your THOR account name and password (the same as for SSH). You start in your **Home** workspace
  (switch any time from the workspace button).
- **Access password**: for people without a THOR account; the administrator gives it out, and it works until its
  expiry date. You choose a workspace each time you visit.
- **Keep me signed in on this computer** keeps you signed in for a year in this browser (counted from your last
  visit); without it you are signed out when the browser closes. **Sign out** is in the top bar of every page.
- Five wrong passwords in a row lock the account and the computer out for 15 minutes. JupyterLab (`/lab`) keeps its
  own sign-in, and GREAT's programming interfaces (rGREAT, `greatStart.php`) work without signing in.

The home page (`/`; every module has its own address below it: `/genome-canvas/`, `/great/`, `/alphagenome/`,
`/spatial/`, `/single-cell/`, `/crispr/`, `/workbench/`) groups the modules — *Genome and regions* (Genome Canvas,
GREAT, AlphaGenome), *Omics Canvas: single-cell, spatial and CRISPR screens* and *Omics Workbench: analysis on the
lab's servers* — and shows whether each service is online (AlphaGenome: *running*, or *start on demand* —
[below](#alphagenome-predictions-from-sequence)), how many datasets your workspace has in each viewer (*yours*) and
how many the lab shares ([section 6](#6-shared-data)).

![Home page, light and dark](images/hub.png)

- **Workspace** (top right): your personal space, the same in every module (Genome Canvas, GREAT and the viewers).
  The button opens one chooser everywhere: pick, find or *Create* a workspace. **Manage workspaces…** in it hides or
  restores Home workspaces (your own) and deletes manual ones (those you created; administrators: any); files are
  never deleted. Choosing a workspace in one page switches the other open pages too. Datasets you add belong to it and
  show in its lists only. A dataset's **link opens for anyone** you send it to.
- **What you may change**: signed in with your THOR account you rename, edit, replace and delete what is yours — what you
  made in any workspace, and everything in your own ones (your Home, those you created). Other people's you can use, add
  and copy; a name they took asks for another one. Signed in with an access password you add and use everything but
  delete or replace nothing. Administrators may change everything, also what was made before the site kept who made it.
- **Theme**: light / dark follows your system; the moon / sun button switches it, for every module at once.
- The **Omics Studio** button at the top left of every page (Genome Canvas, GREAT and the admin page too) returns to
  the home page. Each part has its own icon, in the browser tab and in its Mac app: Omics Studio (the home page,
  sign-in and admin), Genome Canvas, GREAT, Omics Canvas (the viewers) and Omics Workbench.

## 2. Genome Canvas

`/genome-canvas/` — an IGV.js genome browser with the lab's server files.

![Genome Canvas with enhancer–gene loops from the Perturb viewer](images/genome-canvas-loops.png)

- **Find a place**: type a gene, rsID or region in the locus box (`/` or ⌘K jumps there); change the genome (hg38,
  hg19, mm39, mm10, rn7, danRer11, dm6, sacCer3, or **Reference** for your own FASTA / 2bit).
- **Add tracks**: **Open server files** browses `/nfs` without uploading (BAM, CRAM, VCF, BigWig, BigBed, BED, BEDPE
  loops, Hi-C, GWAS / QTL summary statistics with LD, GTF, SEG, MAF …; index files are found automatically).
  **Shared tracks** lists every server file anyone in the lab has loaded — tick and load them without looking for
  their paths ([section 6](#6-shared-data)).
  **Public data** searches ENCODE, GTEx, Roadmap and 4DN hubs or takes a UCSC / WashU hub URL or any track URL.
- **Genome builds**: a file that says it is on another build than the view (chromosome sizes in its header, or
  *hg19* / *GRCh37* … in its name) asks before loading: **Convert to hg38** writes a converted copy to the Genome
  Canvas data folder (never next to the original) and loads it; **Load it as it is** or **Skip this file**.
  **Liftover** (under the source buttons) converts pasted regions or the current view between hg19 ↔ hg38 and
  mm10 ↔ mm39 (click a result to go there, or copy them as BED), and track files in the view (BED, narrowPeak,
  bedGraph, bigWig, BAM, GTF/GFF, VCF, BEDPE).
- **LocusCompare**: compare a GWAS track with GTEx eQTLs, as [locuscompare.com](http://locuscompare.com) does.
  - Open it from a GWAS track's menu (right-click the track → **LocusCompare with GTEx eQTLs…**), from a SNP's popup
    (**Compare with GTEx eQTLs ›**, with that SNP as the lead) or with **LocusCompare** next to **Liftover** (in the Mac
    app: the same button, or **File → LocusCompare…**, ⌥⌘C).
  - The figure plots each variant's GWAS −log₁₀ P against its eQTL −log₁₀ P, with a LocusZoom panel for each study
    and the genes below. Points are colored by r² with the lead SNP (purple diamond), as in the GWAS tracks.
  - Pick the **eQTL source and tissue**: *GTEx v8 · all pairs* (every tested variant–gene pair; all 49 tissues on
    THOR), *GTEx v10 · all pairs* (every tested pair with more donors, e.g. 268 instead of 213 for Artery - Coronary,
    so eQTL p-values are often smaller; the three arteries so far) or *GTEx v11 · significant pairs* (only the pairs
    below each gene's threshold, so the plot has fewer points). Then the **gene** (*Best match* is the eGene whose
    eQTLs best overlap the GWAS signal), the **LD** population (1000 Genomes EUR, AFR, AMR, EAS, SAS, ALL, or the
    study's own LD) and the region (up to 3 Mb).
  - The lead SNP is the one with the smallest sum of the two p-values. **Click a point** to make it the lead.
  - GWAS files with groups (e.g. one per ancestry) show one group at a time. A file that lists only the variants in
    high LD with its signals shows few points; use **The study's own LD** for it.
  - **SVG**, **PNG**, **PDF** and **Table** (both p-values, betas and r² of every shared variant) download the figure and
    its data; **Show lead** goes to the lead SNP in the browser.
  - On a new server, `genome-canvas/tools/fetch_external_data.py --configure` downloads the public data this uses
    (GTEx, 1000 Genomes, GENCODE genes, the Aragam 2022 CAD GWAS, liftover chains) and adds it to the configuration
    (see [External data](../genome-canvas/README.md#external-data)).
- **Arrange**: drag the six-dot grip to reorder tracks; right-click a track for color, height, data range and display
  mode; remove it in the track list on the left. Assay colors are automatic and stay the same in both themes.
- **Mark**: **Highlight** then drag over the tracks to shade a region (pick the color next to it; **Clear** removes
  all); **Center guide** draws a line at the center.
- **Keep and share**: **Favorites** saves the whole view (tracks, locus, highlights) as a named profile in your
  workspace; **Share** on a Favorite lists it for the lab (others **Load** it or **Save a copy**; only you, or whose workspace it is in, change it);
  **Share** in the top bar copies a link that restores the view; **PNG**, **SVG** and **PDF** (beside Clear) save the canvas with a transparent
  background. Exported figures (here and in the other viewers) are set in Arial.
- **Links from other modules** open a region with highlights and tracks, e.g.
  `/genome-canvas/?locus=chr6:33,557,481-33,857,780&highlight=chr6:33,707,481-33,707,780` (the Perturb viewer adds
  the screen's loops this way).

### GREAT: what a region set is near

`/great/` — GREAT (Genomic Regions Enrichment of Annotations Tool, McLean et al. 2010) as its original
server computed it; great.stanford.edu is offline. It assigns each region to the genes whose regulatory domains hold
it and tests GO terms, mouse and human phenotypes and single genes.

![GREAT input page](images/great-form.png)

- **Open it** from a region track's menu in Genome Canvas (right-click a BED / narrowPeak track → **GREAT enrichment
  of these regions…**, which brings that track as the test set), with the **GREAT** button under the source buttons
  (in the Mac app: the same button or **File → GREAT Enrichment…**, ⌥⌘G, which open it in your browser), or from the
  Omics Studio home page.
- **Regions**: upload a file, paste regions, pick a server file or give a public URL. Any BED flavor, narrowPeak,
  CSV/TSV tables whose header names the chromosome, start and end columns (e.g. a `GRanges` exported from R), MACS
  `.xls` and `chr1:1,000-2,000` lists are read; `.gz` and `.zip` too. Chromosome names such as `1` or `MT` are
  understood. Contigs outside the assembly and broken lines are skipped and listed under **How the input was read**.
- **Background**: the whole genome (GREAT's binomial test over regions plus a hypergeometric test over genes), or
  your own background set (a hypergeometric test over regions; e.g. all peaks of a factor, testing those without its
  motif).
- **Association rule**: GREAT's defaults (basal 5 kb upstream and 1 kb downstream, extended up to 1 Mb; curated
  domains for SHH, the HOXD cluster and β-globin) or two nearest / single nearest gene. **Reading the regions** sets
  0- or 1-based coordinates and whether peaks are placed at their summit.

![GREAT results: association graphs and enrichment tables](images/great-results.png)

- **Results** open after a few seconds: the three region-gene association graphs and one table per ontology.
  The default view, as in GREAT, shows terms significant by both tests (FDR ≤ 0.05) with a region fold enrichment of
  at least 2; switch to the binomial test only or all terms, change the thresholds, the term annotation count range or
  search terms. Click a column to sort; **Columns** adds hidden ones (Bonferroni p, expected hits, genome fraction …).
  Bold p-values pass the threshold; bold terms pass both tests.
- **Click a term** for its regions and genes: graphs against all regions, region → genes and gene → regions tables,
  links that open a region or a gene's regulatory domain in Genome Canvas with the term's regions as a track, and
  downloads.

![GREAT term details](images/great-term.png)

- **Export**: all data as GREAT's `.tsv`, the shown tables as `.tsv` or HTML, the region-gene associations, the regions
  as BED; each graph as SVG, PNG or PDF (Arial). **Copy link** shares the results (kept 30 days).
- **From R**: rGREAT's online functions work against this server:

  ```r
  library(rGREAT)
  source("http://171.65.68.140:8892/great/rgreat.R")
  job <- submitGreatJob(gr, genome = "hg38", request_interval = 0)
  getEnrichmentTables(job); getRegionGeneAssociations(job); plotRegionGeneAssociations(job)
  ```

  Scripts can use GREAT's batch interface, e.g. `curl -F outputType=batch -F requestSpecies=hg38 -F
  requestFile=@peaks.bed.gz http://171.65.68.140:8892/great/public/cgi-bin/greatStart.php`; the
  **API & rGREAT** section at the bottom of the page lists these with the server's current limits.
- **GREAT 3.0.0**: step 1 of the form chooses the GREAT version (4.0.4 by default). GREAT 3.0.0 (hg19, mm10, mm9) uses
  its own gene sets and its larger list of ontologies (Disease Ontology, MSigDB, PANTHER, MGI Expression, InterPro,
  TreeFam, HGNC gene families), rebuilt from current releases, for consistency with analyses made with it. From R:
  `submitGreatJob(gr, genome = "hg19", version = "3.0.0", request_interval = 0)`; in scripts add `version=3`
  (or call `…/great/public-3.0.0/cgi-bin/`). `?version=3` in the page's address selects it.
- **Extra ontologies with GREAT 4.0.4**: *Also test the ontologies GREAT 4.0.4 dropped* (unchecked by default) adds
  GREAT 3.0.0's MSigDB, PANTHER, MGI Expression, Disease Ontology, InterPro, TreeFam and HGNC gene families, built for
  GREAT 4.0.4's genes (hg38 too); the seven GREAT 4.0.4 ontologies give the same results either way. In the API:
  `extraOntologies=1`; from rGREAT: `base_url = "http://171.65.68.140:8892/great/public-extra/cgi-bin"`.

### AlphaGenome: predictions from sequence

`/alphagenome/` — the lab's local [AlphaGenome](https://github.com/google-deepmind/alphagenome) model on FREYA's two
GPUs, shown in **AlphaGenome Atlas**. It predicts chromatin accessibility (DNase, ATAC), H3K27ac and RNA for a region
of up to 524 kb, with the coronary smooth muscle models (CL:0002592) and the pretrained biosamples. It also gives the
effect of a variant (REF, ALT and Δ = ALT − REF) and the JASPAR motifs of the region. GRCh38 only; for research, not
clinical use.

- **Start it** first. It is not kept running, so that the GPUs stay free for other work. Open AlphaGenome from the home
  page (*Genome and regions*) and press **Start AlphaGenome**. Loading the model takes about 1–3 minutes; the page
  shows both GPUs' memory and opens the Atlas when it is ready. If it is already running, the button is **Open
  AlphaGenome Atlas**.
- **In the Atlas**, type a locus, a gene (`APOL1`, `ENSG…`) or an rsID (`rs429358`) in the locus box. Choose the
  biosample and tracks on the left, then **Run prediction**. For a variant, fill in position / REF / ALT, or resolve
  an rsID, and switch the view between REF, ALT and Δ at the top right. **AlphaGenome** at its top left goes back to the
  start / stop page, **Omics Studio** to the home page.
- **ChromBPNet** in the Atlas: switch on **CHROMBPNET · ATAC** below *Variant effect*, tick up to 8 cell types from
  **WashU**, **IGVF13** and **CZI** (the buttons switch the list; choices in every group are kept and shown below it),
  then **Score variant** (or run the AlphaGenome variant prediction: ChromBPNet scores it
  too). Each cell type's score is the mean of its 5 folds, as the lab's ChromBPNet variant scoring computes it: log₂
  fold change ALT / REF, JSD, active allele quantile (AAQ), IPS, in a peak, and **HIT** when |log₂FC| ≥ 0.25,
  AAQ ≥ 0.05 and the variant lies in a peak (or increases accessibility). Below the motif track: the predicted ATAC
  per cell type and the contribution scores of REF and ALT as base letters (**120 bp** zooms in). An AAQ marked
  *(est.)* comes from 5,000 peaks per fold until the full reference is computed; the dot beside a cell type is amber
  for the estimate, blue for all peaks.

![AlphaGenome Atlas with ChromBPNet: rs17293632 (SMAD3) scored by three smooth muscle and endothelial models](images/alphagenome-chrombpnet.png)

![ChromBPNet tracks at 120 bp: predicted ATAC (ALT − REF) and the contribution scores of REF and ALT over the AP-1 site](images/alphagenome-chrombpnet-tracks.png)
- **In Genome Canvas** (hg38): the **AlphaGenome** button beside GREAT in the track library (its dot: green running,
  amber starting, grey off) opens a panel with the same on / off switch. When it is on,
  choose **AG1 · local** (the lab's GPUs, with the smooth muscle models) or **AG2 · API** (Google's AlphaGenome 2), a
  cell type (default: coronary artery smooth muscle cells) and its outputs. **Predict this view** adds them as
  `AG · …` tracks for the region in view (up to 524 kb). **AG predict** above the tracks (grey while AlphaGenome is
  off) takes an rsID: Genome Canvas jumps to a 131 kb window around it, highlights the variant and adds, per output, a
  REF / ALT overlay and an ALT − REF track, whose label gives ALT − REF at the SNP and the window's largest change
  (e.g. `at SNP +0.21 · max +0.25`). These tracks are not saved in Favorites or share links: predict again.
- **It stops by itself** after an hour without predictions. Open Atlas tabs don't keep it running; batch SNP
  predictions on FREYA do. **Stop and free the GPUs** stops it at once. If someone else used it in the last
  10 minutes, or a batch job is running, only an administrator can stop it.

## 3. Spatial viewer

`/spatial/` — tissue sections: Xenium, Visium / Visium HD, Slide-seq, spatial ATAC and other data with cell or spot
coordinates. Without a dataset in the address the page lists your datasets ([section 7](#7-adding-and-managing-data)).

![Visium heart: clusters over the H&E image](images/spatial-he.jpg)

- **Dataset / sample**: the menu at the top left switches datasets and the samples of a multi-sample dataset
  (sections, time points); the address (`?s=sample`) keeps the choice, so you can share it.
- **Navigate**: scroll to zoom, drag to pan, **Fit** to see everything; the scale bar shows µm when the data has a
  known pixel size.
- **Cell annotation**: pick a column (cell type, cluster, …); click a category to show or hide it (Alt-click: only
  it), its swatch to change its color, *Show all* / *Hide all*. Shown / hidden belongs to that column; to keep a subset
  while you look at another column, click **Keep only these cells** — e.g. show only *donor1* under *individual*,
  keep, then color by *cell type*: only donor1's cells are drawn and counted. Filters appear as chips
  (*Only individual: donor1 ×*), combine with each other, apply to gene coloring, regions and CSV export, and are kept
  in the page address. On a UMAP or other embedding, **Labels on the plot** writes each shown category's name at the
  center of its cells (the slider sets their size; they are also in PNG, SVG and PDF exports, and the choice is remembered).
- **Gene expression**: type a gene (or pick a numeric annotation such as counts). Choose log-normalized or raw values,
  a colormap, the min / max range (histogram above), and whether cells at or below the minimum are gray, hidden or
  colored. With several assays (e.g. RNA, peaks, gene activity, chromVAR) choose it in **Assay**.
- **Module score**: paste a gene list (spaces, commas, semicolons or new lines; quotes and brackets are ignored) and
  **Score cells**. Names are matched ignoring case (MYH11 → Myh11 in mouse data); the note lists what was matched by
  another spelling and what is not in the dataset. **AUC (AUCell)** scores where the genes rank among each cell's top
  5% of genes (0–1, comparable across samples); **Seurat AddModuleScore** is the mean expression minus control genes
  of similar expression, as in Seurat. The first score of a dataset ranks every cell's genes once (seconds to two
  minutes); later ones take about a second. **Save** keeps a score under a label: it is listed under the box and with
  the numeric annotations, opens without computing for everyone who has the dataset, and only you (or whose workspace it is in) can delete it.
  Saved scores are small files kept by the hub, not written into the dataset.
- **Export & plots**: the expression of some genes in some cells, as a file or a plot.
  - **Genes**: paste them as for a module score. Leave the box empty for every gene (best as Matrix Market).
  - **Cells**: *All cells*, *Cells shown* (what the legend and filters keep), the *Selected region*, or *By annotation*
    (tick clusters or other categories of a column).
  - **Values**: *Normalized*, log1p(counts / total × 10,000) as the viewer shows them, or raw *Counts*. Counts are not
    available when the data has no counts (values stored as given).
  - **Annotation column**: adds a column such as the cell type next to each cell.
  - **Export matrix** writes CSV, TSV or gzip-compressed CSV, with cells or genes as rows, or a 10x-style Matrix Market
    folder (zip of `matrix.mtx`, `features.tsv`, `barcodes.tsv`, `metadata.tsv`) that Seurat's `ReadMtx` and scanpy's
    `read_10x_mtx` open.
  - **Copy API call** copies the same request as a `curl` command (see [Tips](#10-tips)).
  - **Plot** draws one gene, one module score (saved, or the one just computed) or one numeric annotation in the
    chosen cells, as a **Violin** plot (as Seurat's `VlnPlot`) or a **Ridge** plot (as `RidgePlot`), grouped by an
    annotation, with the groups' colors.
    - **Points** shows up to 400 cells per group.
    - **Above 0 only** leaves out cells with no expression.
    - Hover a group for its cells, % above 0, median and mean.
    - The plot window saves **SVG**, **PNG**, **PDF** or the per-group numbers (**Table**).
    - One plot is computed at a time.
- **Image**: the tissue image is drawn under the cells — H&E or IHC in its own colors with an **Opacity** slider,
  fluorescence channels (Xenium morphology) each with its color; **Black / White / Gamma** adjust the contrast.
- **Regions**: draw a box (▭) or a free shape (✎) on the tissue to select cells. The panel then shows their composition;
  **Crop to selection** (and **Invert**) shows only them, **Save…** keeps the region in this browser,
  **Export cells (CSV)** downloads the cells (all or the selection) with their annotations.
- **Display**: layout (spatial or an embedding such as UMAP), cells as points or segmentation polygons, point size,
  opacity, and the background (theme color or your own). **⬇ PNG**, **SVG** and **PDF** export the view with a transparent background: in SVG and PDF the cells,
  labels and scale bar are vector shapes and text (only the cells in view), the tissue image is embedded as a picture.

![Gene expression on the H&E image](images/spatial-gene.jpg)

![Slide-seq aorta colored by cell type](images/spatial-slideseq.png)

Spatial ATAC data has the same accessibility panel as the single-cell viewer below.

## 4. Single-cell viewer

`/single-cell/` — scRNA-seq, snRNA-seq, multiome and scATAC on UMAP or any embedding. The controls are those of the
spatial viewer (annotation, gene, regions, display, PNG / SVG / PDF, module scores); the layout menu switches embeddings. An
integrated UMAP is shown first when there is one (Harmony `umap_h` / `umap.harmony`, WNN, bridge integration, scVI,
CCA/RPCA …), else the first embedding.

![Mouse SMC time course: all cells by cell type](images/sc-umap.png)

![Gene expression on the SMC lineage](images/sc-gene.png)

- **Samples**: a dataset can hold several samples (here scRNA-seq of the SMC lineage, of all cells, and scATAC-seq).
- **Multiome / scATAC**: choose the **Assay** — RNA, peaks, gene activity, chromVAR (diverging colors around 0; the
  motif's sequence logo is shown).
- **Chromatin accessibility** panel (with any assay that has genomic positions): coverage of each cell group around
  the gene you type, the dataset's peaks and gene models. ◀ ▶ move, ＋ － zoom, *Same scale* compares groups, the peak
  threshold filters peaks; drag over the tracks to mark a region and **Color cells by this region**.

![scATAC: gene activity of Tcf21 and accessibility around it](images/sc-atac.png)

## 5. Perturb viewer

`/crispr/` — enhancer screens (e.g. TAP-seq) and Perturb-seq, from SCEPTRE, IGVF or any target / gene / log2FC /
p-value table. The menu at the top switches screens (combined screens are listed under their name). A screen's
interactive reports open from buttons next to it, labelled by the page's own title (**Gene Program Explorer** for
PerturbNMF): one next to the screen's results (`…/perturbnmf/gene_program_explorer/report/`) is found on its own. The
screen's owner links others or removes them with the folder button there (**Link Gene Program Explorer…** when there
is none) or **Reports…** on the CRISPR datasets page: browse to the HTML file, select it, **Add selected file**. Volcano plots: up-regulated red, down-regulated blue.

**Enhancer screens** — every enhancer–gene test:

![Enhancer screen: volcano plot and the selected enhancer](images/crispr-enhancer.png)

- Search a gene, an enhancer or `chr:start-end`; **Significant only** keeps tests at FDR < 0.1. **Export table (CSV)**
  under the search saves every test shown (all columns: element, position, gene, log2FC, P, FDR, guides), and
  **Download (CSV)** in the enhancer's panel saves its tested genes.
- Click a point or a row: the enhancer's tested genes with log2FC, P and FDR.
- **Open ±150 kb in Genome Canvas** shows the region with the enhancer highlighted and two loop tracks — the screen's
  significant and all tested enhancer → gene links (arc height = |log2FC|); the gene buttons open the gene in Genome
  Canvas (with the loops) or in the single-cell viewer.

**Perturb-seq** — targets ranked by the number of genes they change, and one target's effect on every readout gene:

![Perturb-seq: targets ranked and one knockdown's effects](images/crispr-perturbseq.png)

- Click a target (plot or table); **Knockdown confirmed only** keeps targets whose own expression dropped.
- **Find a gene** shows which perturbations change that gene. CSV downloads: **Export table (CSV)** (the targets
  shown, with knockdown and affected-gene counts), **Download all … results (CSV)** under a target (its effect on every
  readout gene) and under a gene (every perturbation's effect on it).
- Click a column name to sort the target list, the affected genes or the gene programs; click it again to reverse.
- **Analysis** in the header (when a screen has more than one): the 971-gene HCASMC screen shows the SCEPTRE results
  released on IGVF (**SCEPTRE · IGVF**) or the lab's **Mixscale** re-analysis of the same cells (10,423 readout genes;
  log2FC is perturbed vs non-targeting cells). The page reloads with the same target and gene (`?a=mixscale`).
- **Gene programs changed** under a target, for every screen with a PerturbNMF program explorer among its reports: the
  programs whose usage the target changes, as the explorer counts them (its significant regulators: FDR < 0.05 and
  |log2FC| > 0.05), with log2FC and FDR. Names come from the explorer, or short names from the lab's program
  annotations for the 971-gene screen (hover for the category and the full annotations). Click a program to open its
  page in the program explorer.

## 6. Shared data

Everything anyone in the lab has loaded is listed for everyone, so you can open what a colleague already converted or
found without asking for its path. There is one list per module: **Shared tracks** in Genome Canvas, and **Shared
datasets** (**Shared screens** in the Perturb viewer) in the other three. Nothing is copied: you add the same files
to your own list.

**Shared datasets** — in the spatial and single-cell viewers the card under the dataset picker, in the Perturb viewer
the button next to the screen picker, and on each dataset page the button next to *Datasets*. The number on it is how
many shared datasets you do not have yet.

![The Shared datasets card in the single-cell viewer](images/shared-card.png)

It lists every dataset anyone has loaded, converted or combined in this viewer: name and source folder, contents
(cells, samples, screen type), who shared it (+ how many others use it) and when it last changed. A combined dataset
is one row with the data it combines inside it, as on the dataset pages: the arrow next to its name opens it, and each
of them can also be added on its own.

![Shared screens in the Perturb viewer: one screen ticked](images/shared-dialog.png)

- Tick one or more and **Add selected** — in a viewer **Add & open**, which opens the first one. They join your
  workspace at once: nothing is copied, nothing is converted again. *open* at the end of a row looks at a dataset
  first, through its owner's link.
- **Not in my workspace** (on by default, like *Only hg38* in Genome Canvas) leaves out what you already have. Switch
  it off to see those too: they are greyed out and marked *in yours*.
- Filter by name, person, technology or path; **Select shown** / **Clear all** work on what is shown.
- **Shared by you** (at the bottom) lists what you added first; **Unshare** takes one off the list for the others
  (your own dataset stays, and it is shared again if you add it again).

**Shared tracks** (Genome Canvas) — the card under **Open server files** lists every file loaded from the shared server
folders, with its folder, format, genome and who loaded it. Tick and **Load selected tracks**. **Only hg38** (the
genome in view) and **Not in this view** (the tracks you have open) are on by default. Files in Home folders are never
listed; **×** on a file you shared first takes it off the list. Files marked *saved view* came from share links made
before the list existed and belong to no one: an administrator can take them off.

**Tracksets** are listed there too: a named group of files, loaded together as separate tracks or as one **layered**
track (signal files overlaid in their colors, like UCSC's *Layered H3K27Ac*; the lab has **Layered H3K27ac (ENCODE)**,
7 cell lines on hg38). The arrow shows a set's files (each can be loaded alone); its files are not listed again on
their own. Make one from ticked files (**Make trackset…**) or from the server tracks in view (the stack button above
the track list): name, *One layered track* or *Separate tracks*, each layer's color. **Edit** on your own set
renames it, reorders, recolors or removes its files, adds files (search the shared tracks by name or folder, or **Add
tracks in view**), or deletes it.

![Shared tracks in Genome Canvas: CpG islands is in view, so only the other three are listed](images/genome-canvas-shared-tracks.png)

**The lists follow the files.** They are checked whenever they are opened and every hour:

- a dataset whose converted files were deleted, or a track whose file was deleted or moved, disappears;
- a dataset converted again, or renamed or given new samples by the person who added it, shows the new version;
  a rewritten track shows its new date;
- a conversion whose source file changed afterwards is marked *source changed* (select the source under **Add data** to
  convert it again), one whose source was deleted *source removed* (it still opens).

## 7. Adding and managing data

Each viewer's page without a dataset (`/spatial/`, `/single-cell/`, `/crispr/`) manages its datasets. **Shared
datasets** next to *Datasets* opens the lab's list ([section 6](#6-shared-data)).

**Add data** — browse `/nfs` (or paste a path) and select a file or folder; the right side says what it is and how
it will be read.

![Adding a Space Ranger output folder](images/manager-add.png)

| Viewer | Reads |
| --- | --- |
| Spatial | `.h5ad` with `obsm["spatial"]` (H&E from `uns["spatial"]`); Seurat / SpatialExperiment `.rds` (Visium, Visium HD, Xenium / FOV, spatial ATAC) with their images; Space Ranger folders (`spatial/` + matrix); Xenium output folders (morphology, cell outlines, post-Xenium H&E with its Xenium Explorer alignment) |
| Single-cell | `.h5ad`; Seurat / Signac / SingleCellExperiment `.rds` (every assay, chromVAR motifs, fragment files → accessibility tracks); `.h5mu` MuData; 10x `.h5`; `.loom` |
| CRISPR | SCEPTRE / IGVF / generic result tables (`.tsv`, `.csv`, `.parquet`) or an `.rds` sceptre_object / data.frame |
| All | folders already in the viewer format (`slide.json`, `project.json`) are loaded as they are |

- **Convert & load** writes the viewer files to `<source>.vizhub/` next to the source (sources are never changed).
  **Advanced** sets the matrix, assay, µm per pixel, spot size, a computed UMAP (with Leiden clusters), the GTF and
  whether to read fragment files.
- **Conversions** run on THOR — close the page or your laptop, they continue. At most 8 run at once (the rest wait in
  line); after a restart they resume from their last finished step, and long ones (large fragment files) say how long
  to expect. **Show log** shows the converter's output.

![A conversion in progress](images/manager-job.png)

**Combine datasets** — put samples of several datasets (sections, time points, conditions; CRISPR: screens) into one
dataset with one link and a sample picker. Order and rename the samples; nothing is copied.

![Combining a Visium and two Slide-seq sections](images/combine-dialog.png)

The list shows combined datasets and multi-sample projects as groups: the arrow opens their samples, and the datasets
that went into a combined one are listed there (with their own **Rename** / **Remove**).

![The dataset list with an expanded project and the Shared datasets button](images/manager-list.png)

- **Edit samples** changes a combined dataset later — and the samples of existing projects (e.g. drop or rename a
  section); a project folder itself is not changed, **Restore the folder's samples** undoes it.
- **Rename** changes the name (not the link). It and **Edit samples** show on your own datasets; **Convert again** is for who
  converted the file or owns it. **Remove** takes a dataset out of your workspace; for converted data
  you converted you may also delete the `.vizhub` folder (administrators: any; kept while a combined dataset or another workspace uses it). Source data is
  never deleted.

## 8. Mac apps

Download from the [latest release](https://github.com/QuertermousLab/omics-studio/releases/latest) (Apple Silicon Macs,
`…-macOS-arm64.zip`), unzip, move to Applications and run once in Terminal
(the apps are not notarized):

```bash
xattr -dr com.apple.quarantine "/Applications/Omics Canvas.app" "/Applications/Genome Canvas.app" "/Applications/Omics Workbench.app"
```

The apps show the server's sign-in page in their window the first time; with **Keep me signed in** they stay signed
in for a year. **Sign Out** is in the application menu (**Omics Canvas → Sign Out**, **Genome Canvas → Sign Out**,
**Omics Workbench → Sign Out**). Genome Canvas.app's This Mac mode needs no sign-in. Light / dark follows the system,
or choose it in **View → Appearance** (⇧⌘T switches): the pages inside the window follow.

**Genome Canvas.app** — the genome browser in a native window: the same canvas with a native track list, genome and
locus fields, highlight tools and workspace menu. **Server** uses THOR's files; **This Mac** starts a built-in backend
for files on your Mac (**Open local files**). The **Shared tracks** card (Server only) opens the lab's shared track
list. **AlphaGenome** beside **GREAT** (Server only, from 1.11.0) opens the AlphaGenome panel over the canvas (on /
off, AG1 / AG2, cell type, outputs, Predict this view); **AG predict** in the toolbar, grey while AlphaGenome is off,
takes an rsID (see [AlphaGenome](#alphagenome-predictions-from-sequence)). Shortcuts: ⌘O server files, ⌘D public data,
⇧⌘L shared tracks, ⇧⌘S favorites, ⇧⌘E PNG, ⌥⇧⌘E PDF (File → Export SVG… too), ⌥⌘A AlphaGenome, ⌥⌘V AlphaGenome variant effect, ⇧⌘T light / dark,
⌘, server and port forwarding.

![Genome Canvas.app opened from a link: region and highlight](images/app-genome-canvas.png)

**Omics Canvas.app** — the spatial and single-cell viewers and the Perturb viewer in one window. The sidebar picks the viewer
(⌘1 / ⌘2 / ⌘3), your workspace and your datasets: groups (combined datasets, projects) open with the arrow, a sample
opens with a click. Right-click a dataset for **Open**, **Edit Samples…**, **Rename…**, **Remove…**,
**Combine Datasets…**; the stack button above the list combines too. **Shared datasets** (**Shared screens**) under the list
(⇧⌘L) opens the viewer's shared list to add to yours.

![Omics Canvas.app: Visium heart with its H&E image](images/app-omics-spatial.jpg)

![Omics Canvas.app: single-cell viewer](images/app-omics-single-cell.png)

![Omics Canvas.app: Combine datasets](images/app-omics-combine.png)

![Omics Canvas.app in dark mode](images/app-omics-spatial-dark.jpg)

- Toolbar: back, **Datasets** (add, convert, manage — ⌘O), Export (PNG, SVG or PDF; ⇧⌘E PNG, ⌥⇧⌘E PDF), open the page in your browser (⇧⌘B),
  light / dark (⇧⌘T), reload (⌘R).
- Genome Canvas links (from the Perturb viewer) open in **Genome Canvas.app** when it is installed — in place if it
  is already open, keeping its tracks — otherwise in your browser.

**Omics Workbench.app** — the Workbench pages ([section 9](#9-omics-workbench-downloads-and-pipelines)) in their own
window. The sidebar opens **Overview**, **Download data**, **Bulk sequencing**, **Single-cell**, **Jobs** and, for
administrators, **Servers** (⌘1 … ⌘6), and lists your recent jobs (queued and running first, with the current step;
click one for its log). The app checks your jobs every 30 seconds, also with its window closed: a **notification** says
when one finishes or fails (click it for the log; **File → Notify When Jobs End** turns them off) and the **Dock badge**
counts the running ones. ⇧⌘J checks now, ⇧⌘B opens the page in your browser.

**Server and port forwarding** — the apps connect to THOR (171.65.68.140, port 8892) by default. **Server…** in
Omics Canvas's and Omics Workbench's sidebars, **Connect to Server…** / the **Server** button in Genome Canvas (⌘, in
all three) change it:

![Connection settings with SSH port forwarding](images/app-connection-sheet.png)

1. **Server** and **Port**: the Omics Studio gateway. For another lab server use the address and port its
   administrator gives you (`./vizhubctl status` on the server prints them).
2. Off campus without the VPN, or for a server that only listens on its own machine: tick **Connect through SSH port
   forwarding**, then **SSH host** (empty: the server itself) and its **Port** (usually 22), your **Account** on it and,
   optionally, your **Password**. The password is kept in the macOS Keychain; leave it empty to log in with your SSH
   key. The first time, macOS may ask whether the app may use its Keychain item — choose **Always Allow**.
3. **Connect**. The app opens the tunnel itself (like the `ssh -L` command in [section 1](#1-getting-started)), keeps
   it while it runs and reconnects after sleep or a network change. The sidebar shows the connection, e.g.
   `171.65.68.140:8892 · SSH yourname@171.65.68.140`; **Use Default** goes back to THOR without a tunnel.

## 9. Omics Workbench: downloads and pipelines

**Omics Workbench** (home page, bottom group, or `/workbench/`) runs work on the lab's servers in your account. Its
pages are tabs in the top bar, next to **Omics Workbench** (which opens the overview: your recent jobs and the servers'
load). The pipeline pages end with **Where to run**: cards with each server's current CPU, memory and free cores (THOR
is the default), your account and password on that server (sent encrypted, kept only while the job runs), optional
environment lines (`conda activate …`) and an e-mail address for when the job ends. Not every server reaches every
storage: **Browse…** shows the chosen server's folders, as your account there, with shortcuts to its storages. Downloads
into a new folder on a shared storage (writable by everyone, as the lab's folders are) need no account: leave both fields
empty; existing files are never changed or replaced. For any other folder give your account and password on that server. **Check paths on the server** verifies from that server
that the inputs, references, indexes and programs exist and that the output folder can be written; **Show script** shows
exactly what will run. **Start** opens the job's page: its current step, the live log and Stop. Jobs keep running when you
close the page, the browser or the app; **Jobs** lists them.

- **Download data**: paste a link, a whole delivery e-mail (Novogene, MedGenome… — host, port, account and password are
  read from it), an `s3://` address, or a GEO / SRA accession; for GEO choose the raw FASTQs (per run) or processed
  files. Choose the server that has the storage you want, the destination on it and how much of the source's folders to keep, and **Show final paths** before starting.
  The download tries SFTP, lftp, scp and HTTPS in turn, resumes, retries and checks MD5 sums. **Check the destination**
  also tells whether that server has a program for this source and, for `s3://`, the bucket's AWS profile.
  After **List files**, a line says whether the delivery is FASTQ (ready to use) or an Illumina run folder to convert, and
  its folders open on a click, those with FASTQ files first: tick folders or files to download only those.
- **BCL to FASTQ**: for a delivery of raw BCL files (a run folder with `RunInfo.xml` and `Data/`; deliveries with
  `.fastq.gz` files do not need it). Give the folder and **Read run**: sequencer, lanes, reads, and whether the copy is
  complete. Fill the sample table from a sheet found with the run, an uploaded one, cells pasted from Excel, or by hand;
  a 10x index name (`SI-TT-A1`) is enough for its sequences. Choose the library preset (standard, 10x Gene Expression,
  ATAC, multiome ATAC), then **Test on one tile**: in a few minutes it shows each sample's share of the reads. A sample
  without reads, or many undetermined reads, usually means a wrong index or a wrong i5 orientation, and the result says
  so when it can tell. **Back to the table** keeps everything for the whole conversion with **Start**. The finished
  job shows the reads per sample and opens the FASTQ folder in Bulk sequencing or Single cell. The output folder
  must not hold an earlier conversion.
- **Bulk sequencing**: choose RNA-seq, ChIP-seq, CUT&RUN, CUT&Tag or ATAC-seq and the FASTQ folder, then **Find samples**:
  read pairs and lanes are joined into samples with names you can edit (choosing another folder clears the list). RNA-seq proposes groups (the name without its
  replicate number) and lists every pair of groups for DESeq2 (untick or swap any). ChIP-seq marks input / IgG samples and
  gives each sample the control that matches its name (change it, or none); MACS2 calls narrow or broad peaks with your
  cutoffs. ATAC-seq takes your MACS2 options.
- **Single cell**: Cell Ranger GEX, ATAC or multiome, optionally `aggr`, then Seurat. Choose the folder with both
  libraries, or the GEX and the ATAC folder apart. The 10x index (`SI-TT-E1`) and flowcell in a FASTQ name are ignored,
  so `Mult_1_RNA-SI_TT_E1_22V7L7LT4` and `Mult_1-SI_3A_F8_22W32GLT4` become the pair **Mult_1**. Several sequencing runs
  of one library (a `Sequence_Round2/` folder) are one library with one row per run, and merged copies (`merged/`) are
  listed but not ticked, so no read is counted twice. With **Let me review the QC thresholds** the first job proposes per-sample thresholds (median ± 3 MADs of the
  log counts, with floors and caps; TSS enrichment, nucleosome signal and FRiP for ATAC) with a figure per sample; edit
  them on the job's page and **Continue** to filter, cluster, transfer labels from a reference (its label column is
  detected or chosen) and save RDS and h5ad / h5mu. **Seurat only** analyses Cell Ranger outputs that already exist.
- Administrators see every server's load in **Admin → Servers** (CPU, memory, disks and network, and on GPU servers
  each GPU's use and memory and whose jobs hold it) and set the e-mail method in **Admin → Workbench**. The server
  chooser on the analysis pages shows how busy a server's GPUs are.

## 10. Tips

- **Share** any view by copying the address: dataset, sample (`?s=`), gene (`?gene=`) and CRISPR selection are in it.
- **Figures**: every figure saves as PNG, SVG or PDF. SVG and PDF are vector (editable in Illustrator or Inkscape), set
  in Arial; PDF text keeps Arial's name and widths without embedding the font (Arial is on every Mac and Windows PC).
  Every export has a transparent background; set the plot background under *Display* to preview it. Omics Workbench
  writes each figure of a single-cell analysis as PNG, SVG and PDF (enlarge a QC figure to download them).
- **Not private within the lab**: anyone signed in can open dataset links, and every dataset you add (and every
  server file you load in Genome Canvas outside your Home folder) is listed under Shared for the whole lab; workspaces
  keep lists tidy, they are not access control. Do not add data that must stay private.
- **Large data**: 50–100 GB fragment files take hours; the conversion card shows an estimate. Uncheck the fragment files
  under *Advanced* for a quick first look.
- **API**: scripts can read a spatial or single-cell dataset's expression without the viewer. `<id>` is the dataset's
  name in its link (`/single-cell/<id>/`); add `sample=` for a dataset with several samples.
  - `GET /hub/api/datasets/<id>/expression` lists its samples, assays (with or without counts) and annotations.
  - `GET` or `POST /hub/api/datasets/<id>/matrix` returns a file, for example:
    `curl -o smc.csv 'http://171.65.68.140:8892/hub/api/datasets/<id>/matrix?genes=MYH11,ACTA2&obs=cell_type&values=SMC&values=Fibroblast&value=counts'`.
    It takes:
    - `genes` (comma-separated; none means every gene);
    - cells by any of `cells` (cell ids), `indices` (0-based row numbers), `obs` with `values` (an annotation and
      its categories), or `where` (JSON, `{"cluster": ["SMC"], "nCount_RNA": {"min": 500}}`);
    - `value` (`normalized` or `counts`);
    - `format` (`csv`, `tsv`, `csv.gz`, `tsv.gz`, `mtx`);
    - `orient` (`cells` or `genes` as rows);
    - `meta` (annotation columns to add).

    Without cell criteria you get every cell.
  - `GET` or `POST /hub/api/datasets/<id>/distribution` returns one `gene`, saved `module` (its id) or `metric`
    per `group` as JSON: densities, quartiles and sampled points, the data behind the plots.

  In R, `read.csv(url)` reads a CSV link directly.
- **Problems**: a conversion card's **Show log** has the converter's message; the dataset page of each viewer lists
  what it reads. The project's [README](../README.md) covers the server and command-line conversion.
