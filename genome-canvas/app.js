import { assayTypeForTrack, automaticTrackColor } from "./track-colors.mjs?v=20260821.4";
import { installGradientSignalRenderer } from "./signal-style.mjs?v=20261007.2";
import { installRefSeqAllStyle } from "./annotation-style.mjs?v=20260821.3";
import { configureHicHeatmap, installHicHeatmapRenderer } from "./hic-heatmap.mjs?v=20261008.1";
import { installManhattanRenderer } from "./manhattan-style.mjs?v=20261216.1";
import { locusCompareSVG, locusCompareTSV, snpTooltip } from "./locuscompare.mjs?v=20261217.2";
import { DARK_CANVAS, LIGHT_CANVAS, canvasTheme, installDarkCanvasAdapter, setCanvasTheme } from "./canvas-theme.mjs?v=20261007.2";
import { normalizeReferenceResources } from "./reference-resources.mjs?v=20261005.1";
import { announceWorkspace, chooseWorkspace, watchWorkspace } from "./workspace-chooser.mjs?v=20261222.1";
import { installAlphaGenome } from "./alphagenome.mjs?v=20261120.5";
import { figureBlob, saveBlob } from "./figure-export.mjs?v=20261217.1";
import {
  DEFAULT_HIGHLIGHT_COLOR,
  HIGHLIGHT_FILL_ALPHA,
  HIGHLIGHT_OUTLINE_ALPHA,
  genomicExtentFromPixels,
  hexToRgba,
  normalizeHexColor,
  linkedView,
  normalizeHighlights,
  parseRegion,
  visibleHighlightPixels,
} from "./highlights.mjs?v=20261012.3";
import {
  PUBLIC_HUBS,
  filterHubTracks,
  hubsForGenome,
  inferHubKind,
  normalizeWashUHub,
} from "./public-hubs.mjs?v=20260824.3";

// Must run before IGV.js paints its first canvas.
installDarkCanvasAdapter();

// IGV.js writes a track's name into its label with innerHTML (TrackViewport.setTrackLabel, on every viewport it
// builds and after a rename), but names come from file names, links, shared views and public hubs. Labels take the
// name as text instead; IGV reads the label back with textContent (its tooltip and the SVG export), so a name
// shows literally everywhere. Must run before IGV.js builds its first track.
function installPlainTextTrackLabels() {
  const owner = [Element.prototype, HTMLElement.prototype]
    .find((prototype) => Object.getOwnPropertyDescriptor(prototype, "innerHTML")?.set);
  if (!owner) return;
  const descriptor = Object.getOwnPropertyDescriptor(owner, "innerHTML");
  Object.defineProperty(owner, "innerHTML", {
    ...descriptor,
    set(value) {
      if (this.classList?.contains("igv-track-label")) this.textContent = value;
      else descriptor.set.call(this, value);
    },
  });
}
installPlainTextTrackLabels();

// IGV's "Set track name" stores the typed name sanitized as HTML ("A & B" becomes "A &amp; B"), made for its HTML
// label. Labels show names as text, so the track keeps the name as typed (read while IGV's dialog still holds it).
function keepTypedTrackName(track) {
  const dialog = state.browser?.inputDialog;
  const typed = typeof dialog?._input?.value === "string" ? dialog._input.value.trim() : "";
  if (!track || !typed || typeof track.name !== "string") return;
  if (track.name === String(dialog.value ?? "").trim() && track.name !== typed) track.name = typed;
}

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
const appBaseURL = new URL(".", document.baseURI);

function appURL(path = "") {
  return new URL(String(path).replace(/^\/+/, ""), appBaseURL).toString();
}

function localDataURL(url) {
  if (typeof url !== "string") return url;

  let parsed;
  const dataPrefix = `${appBaseURL.pathname.replace(/\/$/, "")}/data/`;
  if (url.startsWith("/data/")) {
    parsed = new URL(appURL(`data/${url.slice("/data/".length)}`));
  } else {
    try {
      parsed = new URL(url, appBaseURL);
    } catch {
      return url;
    }
    if (parsed.origin !== appBaseURL.origin || !parsed.pathname.startsWith(dataPrefix)) return url;
  }

  let dataPath = parsed.pathname.slice(dataPrefix.length);
  const workspaceId = state.config?.workspaceId;
  const hasWorkspaceScope = /^(?:home|manual)-[a-f0-9]{18}\//.test(dataPath);
  if (workspaceId && !hasWorkspaceScope) {
    dataPath = `${encodeURIComponent(workspaceId)}/${dataPath}`;
  }
  parsed.pathname = `${appBaseURL.pathname.replace(/\/$/, "")}/data/${dataPath}`;
  return parsed.toString();
}

function normalizeTrackURLs(config) {
  const normalized = normalizeReferenceResources(config, state.config, appBaseURL);
  if (normalized.url) normalized.url = localDataURL(normalized.url);
  if (normalized.indexURL) normalized.indexURL = localDataURL(normalized.indexURL);
  // a layered (merged) track keeps its own tracks
  if (Array.isArray(normalized.tracks)) normalized.tracks = normalized.tracks.map(normalizeTrackURLs);
  return normalized;
}

function normalizeReferenceURLs(reference) {
  const normalized = normalizeReferenceResources(reference, state.config, appBaseURL);
  for (const key of ["fastaURL", "indexURL", "twoBitURL", "cytobandURL", "aliasURL", "chromSizesURL", "twoBitBptURL", "chromAliasBbURL", "cytobandBbURL", "maneBbURL", "maneTrixURL", "rsdbURL"]) {
    if (normalized[key]) normalized[key] = localDataURL(normalized[key]);
  }
  return normalized;
}

function normalizeBrowserConfigURLs(config) {
  const normalized = { ...config };
  if (Array.isArray(config?.tracks)) normalized.tracks = config.tracks.map(normalizeTrackURLs);
  if (config?.reference && typeof config.reference === "object") {
    normalized.reference = normalizeReferenceURLs(config.reference);
  }
  return normalized;
}

const ui = {
  appName: $("#app-name"),
  workspace: $("#workspace"),
  viewer: $("#igv-container"),
  loading: $("#viewer-loading"),
  genome: $("#genome-select"),
  locusForm: $("#locus-form"),
  locus: $("#locus-input"),
  currentLocus: $("#current-locus"),
  assembly: $("#assembly-badge"),
  viewSpan: $("#view-span"),
  trackList: $("#track-list"),
  trackEmpty: $("#track-empty"),
  trackCount: $("#track-count"),
  trackSummary: $("#track-summary"),
  statusText: $("#status-text"),
  statusDot: $("#status-dot"),
  rootSelect: $("#root-select"),
  breadcrumbs: $("#breadcrumbs"),
  fileBrowser: $("#file-browser"),
  serverPath: $("#server-path-input"),
  selectionSummary: $("#selection-summary"),
  loadSelected: $("#load-selected-button"),
  selectAllFiles: $("#select-all-files-button"),
  clearSelectedFiles: $("#clear-selected-files-button"),
  sharedBrowser: $("#shared-browser"),
  liftoverFrom: $("#liftover-from"),
  liftoverTo: $("#liftover-to"),
  liftoverFile: $("#liftover-file"),
  sharedSearch: $("#shared-search"),
  sharedGenomeOnly: $("#shared-genome-only"),
  sharedNewOnly: $("#shared-new-only"),
  sharedGenomeLabel: $("#shared-genome-label"),
  sharedSelectionSummary: $("#shared-selection-summary"),
  loadShared: $("#load-shared-button"),
  sharedSelectAll: $("#shared-select-all-button"),
  sharedClear: $("#shared-clear-button"),
  shareUrl: $("#share-url"),
  toastRegion: $("#toast-region"),
  hubCatalog: $("#hub-catalog"),
  hubCatalogSearch: $("#hub-catalog-search"),
  hubTrackSearch: $("#hub-track-search"),
  hubTrackEmpty: $("#hub-track-empty"),
  hubTrackBrowser: $("#hub-track-browser"),
  hubTrackList: $("#hub-track-list"),
  hubTrackStatus: $("#hub-track-status"),
  loadHubTracks: $("#load-hub-tracks"),
  hubPrevPage: $("#hub-prev-page"),
  hubNextPage: $("#hub-next-page"),
  profileName: $("#profile-name"),
  profileList: $("#profile-list"),
  igvShell: $(".igv-shell"),
  highlightLayer: $("#highlight-layer"),
  highlightMode: $("#highlight-mode-button"),
  highlightColor: $("#highlight-color-input"),
  clearHighlights: $("#clear-highlights-button"),
  workspaceGate: $("#workspace-gate"),
  workspaceSearch: $("#workspace-search"),
  homeWorkspaceList: $("#home-workspace-list"),
  manualWorkspaceList: $("#manual-workspace-list"),
  hiddenWorkspaceList: $("#hidden-workspace-list"),
  hiddenWorkspaces: $("#hidden-workspaces"),
  workspaceName: $("#workspace-name"),
};

const state = {
  browser: null,
  config: null,
  authenticatedUser: "genome",
  currentGenome: "hg38",
  currentRoot: "",
  currentPath: "",
  selectedFiles: new Map(),
  currentFileEntries: [],
  sharedTracks: [],
  selectedShared: new Map(),
  tracksets: [],
  openTracksets: new Set(),
  editingTrackset: null,
  centerGuide: false,
  syncTimer: null,
  reorderObserver: null,
  publicDataTab: "hubs",
  activeHub: null,
  publicHubTracks: [],
  selectedHubTracks: new Set(),
  selectedHubTrackConfigs: new Map(),
  hubRequestController: null,
  hubRequestToken: 0,
  hubPageOffset: 0,
  hubPageTotal: 0,
  hubPageLimit: 200,
  hubSearchTimer: null,
  highlightMode: false,
  highlights: [],
  highlightDraft: null,
  highlightDrag: null,
  highlightRenderFrame: null,
  highlightResizeObserver: null,
  workspace: null,
  workspaceCatalog: [],
  hiddenHomeWorkspaces: [],
  eventsBound: false,
};

const desktopMode = document.documentElement.classList.contains("desktop-embedded");
let desktopStateTimer = null;

function desktopTrackViews() {
  return trackViews().filter((view) => view.track?.id !== "ideogram");
}

function desktopStateSnapshot() {
  const frames = state.browser?.referenceFrameList;
  const loci = Array.isArray(frames) && frames.length
    ? frames.map((frame) => frame.getLocusString?.() || frame.label).filter(Boolean)
    : state.browser?.currentLoci?.();
  const locus = Array.isArray(loci) ? loci.join(" ") : (loci || ui.locus.value || "");
  return {
    type: "state",
    ready: Boolean(state.browser),
    localMode: Boolean(state.config?.localMode),
    workspace: state.workspace ? { id: state.workspace.id, name: state.workspace.name, kind: state.workspace.kind } : null,
    workspaces: state.workspaceCatalog.map((workspace) => ({
      id: workspace.id,
      name: workspace.name,
      kind: workspace.kind,
    })),
    genome: state.currentGenome,
    locus,
    status: ui.statusText.textContent || "Ready",
    statusMode: ui.statusDot.classList.contains("error") ? "error" : (ui.statusDot.classList.contains("ready") ? "ready" : "busy"),
    highlightMode: state.highlightMode,
    highlightColor: normalizeHexColor(ui.highlightColor.value, DEFAULT_HIGHLIGHT_COLOR),
    highlightCount: state.highlights.length,
    // the native AlphaGenome / AG predict buttons (server mode): { available, phase, canPredict }
    alphaGenome: state.alphaGenome?.snapshot() || { available: false, phase: "unknown", canPredict: false },
    tracks: desktopTrackViews().map(({ track }, index) => ({
      index,
      name: track.name || track.id || "Untitled track",
      format: track.type === "merged" ? `${(track.tracks || []).length} layered tracks` : track.config?.format || track.format || track.type || "track",
      color: trackColor(track),
      height: Number(track.height || track.config?.height || 0),
    })),
  };
}

function postDesktopMessage(message) {
  if (!desktopMode) return;
  try {
    window.webkit?.messageHandlers?.genomeCanvas?.postMessage(message);
  } catch {
    // Running in a regular browser or an older desktop client is harmless.
  }
}

function notifyDesktopHost() {
  if (!desktopMode) return;
  window.clearTimeout(desktopStateTimer);
  desktopStateTimer = window.setTimeout(() => postDesktopMessage(desktopStateSnapshot()), 30);
}

const TRACK_REORDER_COLUMN_WIDTH = 34;
const IGV_TRACK_REORDER_COLUMN_WIDTH = 12;

const TRACK_REORDER_CSS = `
  .igv-track-drag-column {
    box-sizing: border-box !important;
    width: 34px !important;
    min-width: 34px !important;
    flex: 0 0 34px !important;
    padding: 0 5px !important;
    align-items: center !important;
    background: rgb(249, 250, 251) !important;
    border-left: 1px solid rgb(228, 231, 235) !important;
  }

  .igv-track-drag-column > .igv-track-drag-handle {
    box-sizing: border-box !important;
    width: 24px !important;
    min-width: 24px !important;
    position: relative !important;
    cursor: grab !important;
    touch-action: none !important;
    border: 0 !important;
    border-radius: 7px !important;
    background: transparent !important;
    transition: background-color 120ms ease, box-shadow 120ms ease !important;
  }

  .igv-track-drag-column > .igv-track-drag-handle::before {
    content: "";
    position: absolute;
    top: 50%;
    left: 50%;
    width: 4px;
    height: 4px;
    transform: translate(-6px, -50%);
    border-radius: 50%;
    color: rgb(123, 133, 145);
    background: currentColor;
    box-shadow: 0 -8px 0 currentColor, 0 8px 0 currentColor,
      8px -8px 0 currentColor, 8px 0 0 currentColor, 8px 8px 0 currentColor;
    opacity: 0.72;
    transition: opacity 120ms ease, transform 120ms ease;
  }

  .igv-track-drag-column > .igv-track-drag-handle:hover,
  .igv-track-drag-column > .igv-track-drag-handle.igv-track-drag-handle-hover-color {
    background: rgb(241, 243, 245) !important;
    box-shadow: inset 0 0 0 1px rgb(208, 213, 220) !important;
  }

  .igv-track-drag-column > .igv-track-drag-handle:hover::before,
  .igv-track-drag-column > .igv-track-drag-handle.igv-track-drag-handle-hover-color::before {
    opacity: 1;
    transform: translate(-6px, -50%) scale(1.08);
  }

  .igv-track-drag-column > .igv-track-drag-handle:active {
    cursor: grabbing !important;
    background: rgb(223, 231, 252) !important;
    box-shadow: inset 0 0 0 2px rgb(62, 99, 221) !important;
  }

  .igv-track-drag-column > .igv-track-drag-handle.igv-track-drag-handle-selected-color {
    background: rgb(237, 242, 254) !important;
    box-shadow: inset 0 0 0 1px rgb(62, 99, 221) !important;
  }

  .igv-track-drag-column > .igv-track-drag-shim {
    box-sizing: border-box !important;
    width: 24px !important;
    min-width: 24px !important;
    background: transparent !important;
  }

  .igv-container.genome-canvas-highlight-mode .igv-viewport {
    cursor: crosshair !important;
  }

  .igv-container.genome-canvas-dark { color: rgb(216, 222, 233); }
  .igv-container.genome-canvas-dark .igv-track-label {
    border-color: rgb(76, 86, 106) !important;
    background-color: rgba(46, 52, 64, 0.88) !important;
    color: rgb(229, 233, 240) !important;
  }
  .igv-container.genome-canvas-dark .igv-track-label:hover { background-color: rgb(59, 66, 82) !important; }
  .igv-container.genome-canvas-dark .igv-track-drag-column {
    background: rgb(42, 48, 59) !important;
    border-left-color: rgb(59, 66, 82) !important;
  }
  .igv-container.genome-canvas-dark .igv-track-drag-column > .igv-track-drag-handle::before { color: rgb(136, 146, 163); }
  .igv-container.genome-canvas-dark .igv-gear-menu-column > div { background: transparent !important; }
  .igv-container.genome-canvas-dark .igv-gear-menu-column svg { opacity: 0; }
  .igv-container.genome-canvas-dark .igv-track-drag-column > .igv-track-drag-handle:hover,
  .igv-container.genome-canvas-dark .igv-track-drag-column > .igv-track-drag-handle.igv-track-drag-handle-hover-color {
    background: rgb(59, 66, 82) !important;
    box-shadow: inset 0 0 0 1px rgb(76, 86, 106) !important;
  }
  .igv-container.genome-canvas-dark .igv-zoom-in-notice-container,
  .igv-container.genome-canvas-dark .igv-zoom-in-notice div { background-color: rgba(46, 52, 64, 0.9) !important; }
  .igv-container.genome-canvas-dark .igv-zoom-in-notice-container > div,
  .igv-container.genome-canvas-dark .igv-zoom-in-notice div { color: rgb(216, 222, 233) !important; }
  .igv-container.genome-canvas-dark .igv-menu-popup,
  .igv-container.genome-canvas-dark .igv-track-label-popover,
  .igv-container.genome-canvas-dark .igv-track-label-popover__body {
    border-color: rgb(76, 86, 106) !important;
    background: rgb(59, 66, 82) !important;
    color: rgb(236, 239, 244) !important;
  }
  .igv-container.genome-canvas-dark .igv-menu-popup-header,
  .igv-container.genome-canvas-dark .igv-track-label-popover__header {
    border-bottom-color: rgb(76, 86, 106) !important;
    background-color: rgb(67, 76, 94) !important;
  }
  .igv-container.genome-canvas-dark .igv-menu-popup-shim:hover { background-color: rgb(76, 86, 106) !important; }
`;

function installTrackReorderUI() {
  const shadowRoot = ui.viewer.shadowRoot;
  if (!shadowRoot) return;

  let style = shadowRoot.getElementById("genome-canvas-track-reorder-style");
  if (!style) {
    style = document.createElement("style");
    style.id = "genome-canvas-track-reorder-style";
    style.textContent = TRACK_REORDER_CSS;
    shadowRoot.append(style);
  }

  const decorateHandles = (root = shadowRoot) => {
    const handles = [];
    if (root.matches?.(".igv-track-drag-handle")) handles.push(root);
    handles.push(...(root.querySelectorAll?.(".igv-track-drag-handle") || []));
    for (const handle of handles) {
      handle.title = "Drag to reorder track";
      handle.setAttribute("aria-label", "Drag to reorder track");
    }
  };
  decorateHandles();

  state.reorderObserver?.disconnect();
  state.reorderObserver = new MutationObserver((mutations) => {
    for (const mutation of mutations) {
      for (const node of mutation.addedNodes) {
        if (node.nodeType === Node.ELEMENT_NODE) decorateHandles(node);
      }
    }
  });
  state.reorderObserver.observe(shadowRoot, { childList: true, subtree: true });

  if (state.browser && !state.browser.__genomeCanvasReorderGeometry) {
    const originalCalculateViewportWidth = state.browser.calculateViewportWidth;
    state.browser.calculateViewportWidth = function calculateGenomeCanvasViewportWidth(columnCount) {
      const width = originalCalculateViewportWidth.call(this, columnCount);
      return Math.max(80, width - (TRACK_REORDER_COLUMN_WIDTH - IGV_TRACK_REORDER_COLUMN_WIDTH));
    };
    state.browser.__genomeCanvasReorderGeometry = true;
  }
}

const HIGHLIGHT_EXCLUDED_TRACK_TYPES = new Set(["ruler", "sequence", "ideogram"]);

function positionTrackSettingsMenu(trackView, event) {
  const popover = trackView?.trackGearPopup?.popover;
  if (!popover || !event) return;
  const margin = 8;
  Object.assign(popover.style, {
    position: "fixed",
    right: "auto",
    left: "0px",
    top: "0px",
    zIndex: "10000",
  });
  const bounds = popover.getBoundingClientRect();
  const left = Math.max(margin, Math.min(event.clientX + 6, window.innerWidth - bounds.width - margin));
  const below = event.clientY + 6;
  const top = below + bounds.height <= window.innerHeight - margin
    ? below
    : Math.max(margin, event.clientY - bounds.height - 6);
  popover.style.left = `${left}px`;
  popover.style.top = `${top}px`;
}

function presentTrackSettings(trackView, event) {
  if (!trackView?.trackGearPopup || !state.browser?.menuUtils) return;
  state.browser.menuPopup?.hide?.();
  for (const otherView of state.browser.trackViews || []) {
    if (otherView !== trackView && otherView.trackGearPopup?.popover) otherView.trackGearPopup.popover.style.display = "none";
  }
  const menuItems = state.browser.menuUtils.trackMenuItemList(trackView);
  trackView.trackGearPopup.presentMenuList(trackView, menuItems, state.browser.config);
  positionTrackSettingsMenu(trackView, event);
}

function viewportMouseX(event, viewportElement) {
  const rect = viewportElement.getBoundingClientRect();
  return Math.max(0, Math.min(rect.width, event.clientX - rect.left));
}

function cancelHighlightDrag() {
  document.removeEventListener("mousemove", moveHighlightDrag, true);
  document.removeEventListener("mouseup", finishHighlightDrag, true);
  state.highlightDrag = null;
  state.highlightDraft = null;
  scheduleHighlightRender();
}

function beginHighlightDrag(event, viewport) {
  if (!state.highlightMode || event.button !== 0 || !viewport?.referenceFrame) return;
  if (String(viewport.referenceFrame.chr).toLowerCase() === "all") {
    toast("Choose a chromosome before creating a highlight", "error");
    return;
  }
  event.preventDefault();
  event.stopImmediatePropagation();
  cancelHighlightDrag();
  const viewportElement = viewport.viewportElement;
  state.highlightDrag = {
    viewport,
    startX: viewportMouseX(event, viewportElement),
    color: normalizeHexColor(ui.highlightColor.value),
  };
  document.addEventListener("mousemove", moveHighlightDrag, true);
  document.addEventListener("mouseup", finishHighlightDrag, true);
}

function moveHighlightDrag(event) {
  const drag = state.highlightDrag;
  if (!drag) return;
  event.preventDefault();
  event.stopPropagation();
  const viewportElement = drag.viewport.viewportElement;
  const currentX = viewportMouseX(event, viewportElement);
  const extent = genomicExtentFromPixels(
    drag.viewport.referenceFrame,
    drag.startX,
    currentX,
    viewportElement.getBoundingClientRect().width,
  );
  state.highlightDraft = extent ? { ...extent, color: drag.color, id: "draft" } : null;
  scheduleHighlightRender();
}

function finishHighlightDrag(event) {
  const drag = state.highlightDrag;
  if (!drag) return;
  event.preventDefault();
  event.stopPropagation();
  const viewportElement = drag.viewport.viewportElement;
  const currentX = viewportMouseX(event, viewportElement);
  const extent = genomicExtentFromPixels(
    drag.viewport.referenceFrame,
    drag.startX,
    currentX,
    viewportElement.getBoundingClientRect().width,
  );
  cancelHighlightDrag();
  if (!extent) return;
  const highlight = {
    ...extent,
    id: `highlight-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
    color: drag.color,
  };
  state.highlights.push(highlight);
  scheduleHighlightRender();
  setStatus("Highlight added · drag again or turn Highlight off");
  toast(`Highlighted ${highlight.chr}:${highlight.start.toLocaleString()}-${highlight.end.toLocaleString()}`);
}

function installTrackInteractions() {
  if (!state.browser) return;
  for (const trackView of state.browser.trackViews || []) {
    const type = trackView.track?.type;
    for (const viewport of trackView.viewports || []) {
      const element = viewport.viewportElement;
      if (!element) continue;

      if (!element.__genomeCanvasSettingsMenu) {
        element.__genomeCanvasSettingsMenu = true;
        element.addEventListener("contextmenu", (event) => {
          event.preventDefault();
          event.stopImmediatePropagation();
          presentTrackSettings(trackView, event);
        }, true);
      }

      if (!HIGHLIGHT_EXCLUDED_TRACK_TYPES.has(type) && !element.__genomeCanvasHighlightDrag) {
        element.__genomeCanvasHighlightDrag = true;
        element.addEventListener("mousedown", (event) => beginHighlightDrag(event, viewport), true);
      }
    }
  }
}

function setHighlightMode(enabled) {
  state.highlightMode = Boolean(enabled);
  ui.highlightMode.setAttribute("aria-pressed", String(state.highlightMode));
  state.browser?.root?.classList.toggle("genome-canvas-highlight-mode", state.highlightMode);
  if (!state.highlightMode) cancelHighlightDrag();
  setStatus(state.highlightMode ? "Highlight mode · drag across any track" : "Ready");
  notifyDesktopHost();
}

function clearHighlights() {
  state.highlights = [];
  state.highlightDraft = null;
  scheduleHighlightRender();
  setStatus("Highlights cleared");
  toast("All highlights cleared");
  notifyDesktopHost();
}

function highlightViewportBounds(referenceFrame) {
  const entries = [];
  for (const trackView of state.browser?.trackViews || []) {
    if (HIGHLIGHT_EXCLUDED_TRACK_TYPES.has(trackView.track?.type)) continue;
    for (const viewport of trackView.viewports || []) {
      if (viewport.referenceFrame === referenceFrame && viewport.viewportElement?.isConnected) entries.push(viewport.viewportElement);
    }
  }
  if (!entries.length) return null;
  const rects = entries.map((element) => element.getBoundingClientRect()).filter((rect) => rect.width > 0 && rect.height > 0);
  if (!rects.length) return null;
  return {
    viewport: rects[0],
    top: Math.min(...rects.map((rect) => rect.top)),
    bottom: Math.max(...rects.map((rect) => rect.bottom)),
  };
}

function appendHighlightRegion(highlight, referenceFrame, isDraft = false) {
  const bounds = highlightViewportBounds(referenceFrame);
  if (!bounds) return;
  const pixels = visibleHighlightPixels(highlight, referenceFrame, bounds.viewport.width);
  if (!pixels) return;
  const shellRect = ui.igvShell.getBoundingClientRect();
  const color = normalizeHexColor(highlight.color);
  const region = document.createElement("div");
  region.className = `genome-highlight-region${isDraft ? " draft" : ""}`;
  region.style.left = `${bounds.viewport.left - shellRect.left + ui.igvShell.scrollLeft + pixels.left}px`;
  region.style.top = `${bounds.top - shellRect.top + ui.igvShell.scrollTop}px`;
  region.style.width = `${pixels.width}px`;
  region.style.height = `${Math.max(2, bounds.bottom - bounds.top)}px`;
  region.style.setProperty("--highlight-fill", hexToRgba(color, HIGHLIGHT_FILL_ALPHA));
  region.style.setProperty("--highlight-draft-fill", hexToRgba(color, HIGHLIGHT_FILL_ALPHA / 2));
  region.style.setProperty("--highlight-outline", hexToRgba(color, HIGHLIGHT_OUTLINE_ALPHA));
  region.title = `${highlight.chr}:${Math.floor(highlight.start).toLocaleString()}-${Math.ceil(highlight.end).toLocaleString()}`;
  ui.highlightLayer.append(region);
}

function renderHighlights() {
  state.highlightRenderFrame = null;
  ui.highlightLayer.replaceChildren();
  ui.highlightLayer.style.width = `${Math.max(ui.igvShell.clientWidth, ui.igvShell.scrollWidth)}px`;
  ui.highlightLayer.style.height = `${Math.max(ui.igvShell.clientHeight, ui.igvShell.scrollHeight)}px`;
  for (const referenceFrame of state.browser?.referenceFrameList || []) {
    for (const highlight of state.highlights) appendHighlightRegion(highlight, referenceFrame);
    if (state.highlightDraft) appendHighlightRegion(state.highlightDraft, referenceFrame, true);
  }
  ui.clearHighlights.disabled = state.highlights.length === 0;
}

function scheduleHighlightRender() {
  if (state.highlightRenderFrame !== null) window.cancelAnimationFrame(state.highlightRenderFrame);
  state.highlightRenderFrame = window.requestAnimationFrame(renderHighlights);
}

function installHighlightUI() {
  const swatch = $(".highlight-color span");
  swatch.style.background = normalizeHexColor(ui.highlightColor.value, DEFAULT_HIGHLIGHT_COLOR);
  state.highlightResizeObserver?.disconnect();
  state.highlightResizeObserver = new ResizeObserver(scheduleHighlightRender);
  state.highlightResizeObserver.observe(ui.viewer);
  state.highlightResizeObserver.observe(ui.igvShell);
  if (state.browser?.columnContainer) state.highlightResizeObserver.observe(state.browser.columnContainer);
  installTrackInteractions();
  scheduleHighlightRender();
}

// The canvas palette follows the page theme; DARK_CANVAS.background matches
// --canvas in styles.css.
function syncCanvasTheme() {
  const dark = document.documentElement.dataset.theme === "dark";
  setCanvasTheme(dark ? DARK_CANVAS : LIGHT_CANVAS);
  const root = state.browser?.root;
  if (!root) return;
  root.classList.toggle("genome-canvas-dark", dark);
  for (const view of state.browser.trackViews || []) view.repaintViews?.();
}

function setStatus(message, mode = "ready") {
  ui.statusText.textContent = message;
  ui.statusDot.className = `status-dot ${mode === "busy" ? "" : mode}`.trim();
  notifyDesktopHost();
}

function toast(message, type = "success") {
  const node = document.createElement("div");
  node.className = `toast ${type === "error" ? "error" : ""}`.trim();
  node.textContent = message;
  ui.toastRegion.append(node);
  window.setTimeout(() => node.remove(), 4200);
}

function showDialog(id) {
  const dialog = document.getElementById(id);
  if (!dialog.open) dialog.showModal();
  document.body.classList.add("modal-open");
}

function closeDialog(id) {
  const dialog = document.getElementById(id);
  if (dialog.open) dialog.close();
}

function cleanDialogState() {
  if (!$("dialog[open]")) document.body.classList.remove("modal-open");
}

function updatePersistentScrollbar(bar) {
  const scroller = document.getElementById(bar.dataset.scrollTarget);
  const thumb = bar.querySelector("i");
  if (!scroller || !thumb || !bar.clientHeight) return;
  const maximumScroll = Math.max(0, scroller.scrollHeight - scroller.clientHeight);
  const trackHeight = bar.clientHeight;
  const thumbHeight = maximumScroll
    ? Math.max(42, Math.round(trackHeight * scroller.clientHeight / scroller.scrollHeight))
    : trackHeight;
  const maximumTop = Math.max(0, trackHeight - thumbHeight);
  const top = maximumScroll ? Math.round(maximumTop * scroller.scrollTop / maximumScroll) : 0;
  thumb.style.height = `${thumbHeight}px`;
  thumb.style.transform = `translateY(${top}px)`;
  bar.classList.toggle("inactive", maximumScroll === 0);
}

function refreshPersistentScrollbars() {
  window.requestAnimationFrame(() => $$('[data-scroll-target]').forEach(updatePersistentScrollbar));
}

function installPersistentScrollbars() {
  for (const bar of $$('[data-scroll-target]')) {
    if (bar.__genomeCanvasScrollbar) continue;
    bar.__genomeCanvasScrollbar = true;
    const scroller = document.getElementById(bar.dataset.scrollTarget);
    const thumb = bar.querySelector("i");
    if (!scroller || !thumb) continue;

    scroller.addEventListener("scroll", () => updatePersistentScrollbar(bar), { passive: true });
    new ResizeObserver(() => updatePersistentScrollbar(bar)).observe(scroller);
    new MutationObserver(() => updatePersistentScrollbar(bar)).observe(scroller, { childList: true, subtree: true });

    bar.addEventListener("pointerdown", (event) => {
      if (event.target === thumb) return;
      event.preventDefault();
      const bounds = bar.getBoundingClientRect();
      const ratio = Math.max(0, Math.min(1, (event.clientY - bounds.top) / Math.max(1, bounds.height)));
      scroller.scrollTop = ratio * Math.max(0, scroller.scrollHeight - scroller.clientHeight);
    });

    thumb.addEventListener("pointerdown", (event) => {
      event.preventDefault();
      event.stopPropagation();
      const startY = event.clientY;
      const startScroll = scroller.scrollTop;
      const availableTrack = Math.max(1, bar.clientHeight - thumb.getBoundingClientRect().height);
      const maximumScroll = Math.max(0, scroller.scrollHeight - scroller.clientHeight);
      const move = (moveEvent) => {
        moveEvent.preventDefault();
        scroller.scrollTop = startScroll + (moveEvent.clientY - startY) * maximumScroll / availableTrack;
      };
      const stop = () => {
        document.removeEventListener("pointermove", move, true);
        document.removeEventListener("pointerup", stop, true);
      };
      document.addEventListener("pointermove", move, true);
      document.addEventListener("pointerup", stop, true);
    });
    updatePersistentScrollbar(bar);
  }
}

function humanSize(bytes) {
  if (!Number.isFinite(bytes) || bytes < 0) return "—";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${value >= 10 || unit === 0 ? value.toFixed(0) : value.toFixed(1)} ${units[unit]}`;
}

function humanDate(timestamp) {
  if (!timestamp) return "—";
  return new Intl.DateTimeFormat("en-CA", { year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date(timestamp * 1000));
}

function formatSpan(basePairs) {
  if (!Number.isFinite(basePairs)) return "—";
  if (basePairs >= 1_000_000) return `${(basePairs / 1_000_000).toFixed(basePairs >= 10_000_000 ? 1 : 2)} Mb`;
  if (basePairs >= 1_000) return `${(basePairs / 1_000).toFixed(basePairs >= 10_000 ? 1 : 2)} kb`;
  return `${Math.max(1, Math.round(basePairs))} bp`;
}

function inferType(format = "") {
  const value = format.toLowerCase();
  if (["bam", "cram"].includes(value)) return "alignment";
  if (["vcf", "bcf"].includes(value)) return "variant";
  if (["bigwig", "bw", "wig", "bedgraph", "tdf"].includes(value)) return "wig";
  if (["seg"].includes(value)) return "seg";
  if (["maf", "mut"].includes(value)) return "mut";
  if (["bedpe", "interact", "biginteract"].includes(value)) return "interact";
  if (value === "hic") return "interact";
  if (["gwas"].includes(value)) return "gwas";
  if (["qtl"].includes(value)) return "qtl";
  return "annotation";
}

function decorateTrack(config) {
  const candidate = { ...config };
  if (!candidate.format && typeof candidate.url === "string" && /\.hic(?:[?#]|$)/i.test(candidate.url)) {
    candidate.format = "hic";
  }
  const track = configureHicHeatmap(candidate);
  const type = track.type || inferType(track.format);
  track.type = type;
  if (!track.color || /^hsla?\(/i.test(track.color) || track.genomeCanvasAutoColor === true) {
    track.color = automaticTrackColor(track);
    track.genomeCanvasAutoColor = true;
  }
  if (!track.height) {
    if (type === "alignment") track.height = 180;
    else if (type === "wig") track.height = 110;
    else if (type === "interact") track.height = 130;
    else if (type === "gwas") track.height = 220;
    else track.height = 90;
  }
  if (type === "gwas") {
    // Backfill new Manhattan/LD settings when restoring profiles that were
    // saved before these fields were introduced.
    track.significancePValue = 5e-8;
    track.ldEndpoint ||= "api/gwas-ld";
    track.ldLabel ||= "1000 Genomes Phase 3 ALL";
    track.ldMaxWindow ||= 2_000_000;
    if (track.height === 180) track.height = 220;
    if (track.dotSize === 4) track.dotSize = 6;
  }
  if (type === "variant") track.visibilityWindow = track.visibilityWindow || 1_000_000;
  return track;
}

function isHicConfig(config) {
  if (String(config?.format || "").toLowerCase() === "hic") return true;
  return typeof config?.url === "string" && /\.hic(?:[?#]|$)/i.test(config.url);
}

function requiresCustomRenderer(config) {
  return isHicConfig(config) || config?.type === "gwas" || config?.format === "gwas"
    || /\.gwas(?:\.(?:gz|bgz))?(?:[?#]|$)/i.test(String(config?.url || ""));
}

async function loadConfiguredTrack(config) {
  const decorated = decorateTrack(normalizeTrackURLs(config));
  if (requiresCustomRenderer(decorated)) {
    const track = await state.browser.createTrack(decorated);
    if (!track) throw new Error("IGV could not create the track");
    // Install the LD loader before the first feature request, not after the
    // viewport cache has already been populated by loadTrack().
    applyTrackVisualStyle(track, false);
    await state.browser.addTrack(track);
    state.browser.reorderTracks?.();
    await state.browser.layoutChange?.();
    return track;
  }

  const track = await state.browser.loadTrack(decorated);
  applyTrackVisualStyle(track);
  return track;
}

function trackViews() {
  return (state.browser?.trackViews || []).filter((view) => {
    const type = view.track?.type;
    return view.track && type !== "ruler" && type !== "sequence";
  });
}

function trackColor(track) {
  if (typeof track.color === "string") return track.color;
  const configured = track.config?.color;
  if (typeof configured === "string") return configured;
  return automaticTrackColor(track);
}

function applyTrackVisualStyle(track, repaint = true) {
  let changed = installGradientSignalRenderer(track);
  // a layered (merged) track draws its signal layers with the same smoothed renderer
  if (track.type === "merged") {
    for (const layer of track.tracks || []) changed = installGradientSignalRenderer(layer) || changed;
  }
  changed = installHicHeatmapRenderer(track) || changed;
  changed = installManhattanRenderer(track) || changed;
  changed = installRefSeqAllStyle(track) || changed;
  if (assayTypeForTrack(track) === "gene" && !track.__genomeCanvasRefSeqStyle) {
    const color = automaticTrackColor(track);
    track.color = color;
    if (track.config) track.config.color = color;
    changed = true;
  }
  if (changed && repaint) track.trackView?.repaintViews?.();
}

function applyLoadedTrackStyles() {
  for (const view of trackViews()) applyTrackVisualStyle(view.track, false);
  for (const view of trackViews()) view.repaintViews?.();
}

function syncTracks() {
  window.clearTimeout(state.syncTimer);
  state.syncTimer = window.setTimeout(() => {
    const views = trackViews();
    installTrackInteractions();
    scheduleHighlightRender();
    ui.trackCount.textContent = String(views.length);
    ui.trackSummary.textContent = `${views.length} track${views.length === 1 ? "" : "s"}`;
    ui.trackList.replaceChildren();

    if (!views.length) {
      const empty = document.createElement("div");
      empty.className = "track-empty";
      empty.innerHTML = '<svg class="icon" aria-hidden="true"><use href="#i-layers"/></svg><p>Tracks loaded from server files or public URLs appear here.</p>';
      ui.trackList.append(empty);
      notifyDesktopHost();
      return;
    }

    views.forEach(({ track }) => {
      const item = document.createElement("article");
      item.className = "track-item";

      const swatch = document.createElement("span");
      swatch.className = "track-color";
      const layers = track.type === "merged" ? (track.tracks || []).map(trackColor) : [];
      swatch.style.background = layers.length > 1 ? `linear-gradient(135deg, ${layers.join(", ")})` : trackColor(track);

      const copy = document.createElement("div");
      copy.className = "track-item-copy";
      const name = document.createElement("strong");
      name.textContent = track.name || track.id || "Untitled track";
      name.title = name.textContent;
      const meta = document.createElement("small");
      meta.textContent = track.type === "merged"
        ? `${(track.tracks || []).length} layered tracks`
        : track.config?.format || track.format || track.type || "track";
      copy.append(name, meta);

      const remove = document.createElement("button");
      remove.className = "remove-track";
      remove.type = "button";
      remove.textContent = "×";
      remove.title = `Remove ${name.textContent}`;
      remove.setAttribute("aria-label", remove.title);
      remove.addEventListener("click", () => {
        state.browser.removeTrack(track);
        syncTracks();
        toast(`Removed ${name.textContent}`);
      });

      item.append(swatch, copy, remove);
      ui.trackList.append(item);
    });
    notifyDesktopHost();
  }, 60);
}

function updateLocus(referenceFrames) {
  // Without an event payload, read IGV's frames rather than currentLoci(),
  // which returns unformatted fractional coordinates.
  if (!Array.isArray(referenceFrames) && Array.isArray(state.browser?.referenceFrameList)) {
    referenceFrames = state.browser.referenceFrameList;
  }
  let loci = [];
  if (Array.isArray(referenceFrames)) {
    loci = referenceFrames.map((frame) => typeof frame.getLocusString === "function" ? frame.getLocusString() : frame.label).filter(Boolean);
  }
  if (!loci.length && state.browser) {
    const current = state.browser.currentLoci();
    loci = Array.isArray(current) ? current : [current];
  }
  if (!loci.length) return;

  const label = loci.join(" · ");
  ui.locus.value = loci.join(" ");
  ui.currentLocus.textContent = label;

  if (Array.isArray(referenceFrames) && referenceFrames.length === 1) {
    const frame = referenceFrames[0];
    const span = Number(frame.end) - Number(frame.start);
    ui.viewSpan.textContent = formatSpan(span);
  } else {
    ui.viewSpan.textContent = loci.length > 1 ? `${loci.length} loci` : "—";
  }
  // a search rebuilds every track viewport (IGV's updateLoci) before it reports the new locus
  installTrackInteractions();
  scheduleHighlightRender();
  notifyDesktopHost();
}

function setCurrentGenome(genome) {
  state.currentGenome = genome;
  state.alphaGenome?.render();
  ui.assembly.textContent = String(genome || "CUSTOM").toUpperCase();
  $("#hub-current-genome").textContent = genome;
  const existing = [...ui.genome.options].find((option) => option.value === genome);
  if (existing) ui.genome.value = genome;
  else {
    const option = document.createElement("option");
    option.value = genome;
    option.textContent = `${genome} · custom`;
    ui.genome.insertBefore(option, ui.genome.querySelector('[value="__custom__"]'));
    ui.genome.value = genome;
  }
  renderHubCatalog();
  if (state.activeHub && !state.activeHub.assemblies?.includes(genome)) resetHubTrackBrowser();
  notifyDesktopHost();
}

async function loadGenome(genome, name = genome) {
  setStatus(`Loading ${name}...`, "busy");
  await state.browser.loadGenome(genome);
  state.highlights = [];
  state.highlightDraft = null;
  setCurrentGenome(typeof genome === "string" ? genome : genome.id || "custom");
  applyLoadedTrackStyles();
  syncTracks();
  setStatus(`${name} is ready`);
  scheduleHighlightRender();
}

function workspaceKindLabel(workspace) {
  return workspace.kind === "home" ? "SERVER HOME" : "SHARED /NFS";
}

function workspaceMatches(workspace, query) {
  return !query || `${workspace.name} ${workspace.kind}`.toLocaleLowerCase().includes(query);
}

function emptyWorkspaceList(message) {
  const empty = document.createElement("div");
  empty.className = "workspace-list-empty";
  empty.textContent = message;
  return empty;
}

function workspaceChoice(workspace, { hidden = false } = {}) {
  const row = document.createElement("div");
  row.className = "workspace-choice";
  if (state.workspace?.id === workspace.id) row.classList.add("current");
  row.tabIndex = hidden ? -1 : 0;
  row.setAttribute("role", hidden ? "group" : "button");

  const icon = document.createElement("span");
  icon.className = "workspace-choice-icon";
  icon.textContent = workspace.kind === "home" ? "H" : "W";
  const copy = document.createElement("span");
  copy.className = "workspace-choice-copy";
  const name = document.createElement("strong");
  name.textContent = workspace.name;
  const kind = document.createElement("small");
  kind.textContent = hidden ? "HIDDEN SERVER HOME" : workspaceKindLabel(workspace);
  copy.append(name, kind);
  const action = document.createElement("button");
  action.className = `workspace-choice-action${hidden ? " restore" : ""}`;
  action.type = "button";
  action.textContent = hidden ? "Restore" : (workspace.kind === "home" ? "Hide" : "Delete");
  action.title = hidden ? "Restore this Home workspace" : `${action.textContent} workspace`;
  action.addEventListener("click", (event) => {
    event.stopPropagation();
    if (hidden) restoreHomeWorkspace(workspace);
    else removeWorkspace(workspace);
  });
  action.hidden = workspace.mayManage === false;  // administrators, its creator, the Home's own account
  row.append(icon, copy, action);

  if (!hidden) {
    const enter = () => enterWorkspace(workspace);
    row.addEventListener("click", (event) => {
      if (!event.target.closest("button")) enter();
    });
    row.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        enter();
      }
    });
  }
  return row;
}

function renderWorkspaceCatalog() {
  const query = ui.workspaceSearch.value.trim().toLocaleLowerCase();
  const visible = state.workspaceCatalog.filter((workspace) => workspaceMatches(workspace, query));
  const homes = visible.filter((workspace) => workspace.kind === "home");
  const manual = visible.filter((workspace) => workspace.kind === "manual");
  ui.homeWorkspaceList.replaceChildren(...(homes.length ? homes.map((item) => workspaceChoice(item)) : [emptyWorkspaceList("No matching Home workspaces") ]));
  ui.manualWorkspaceList.replaceChildren(...(manual.length ? manual.map((item) => workspaceChoice(item)) : [emptyWorkspaceList("No manual workspaces yet") ]));

  const hidden = state.hiddenHomeWorkspaces.filter((workspace) => workspaceMatches(workspace, query));
  ui.hiddenWorkspaces.hidden = state.hiddenHomeWorkspaces.length === 0;
  $("#hidden-workspace-count").textContent = state.hiddenHomeWorkspaces.length;
  ui.hiddenWorkspaceList.replaceChildren(...(hidden.length ? hidden.map((item) => workspaceChoice(item, { hidden: true })) : [emptyWorkspaceList("No matching hidden workspaces") ]));
}

async function loadWorkspaceCatalog() {
  const payload = await fetchJSON(appURL("api/workspaces"));
  state.workspace = payload.selected || state.workspace;
  state.workspaceCatalog = Array.isArray(payload.workspaces) ? payload.workspaces : [];
  state.hiddenHomeWorkspaces = Array.isArray(payload.hiddenHomeWorkspaces) ? payload.hiddenHomeWorkspaces : [];
  renderWorkspaceCatalog();
  notifyDesktopHost();
  return payload;
}

// Choosing a workspace: Omics Canvas's chooser (workspace-chooser.mjs, the same window in every module); the
// workspace page below (the "gate") is the manager, opened from the chooser's "Manage workspaces…".
async function openWorkspaceChooser({ required = false } = {}) {
  if (state.config?.localMode) return;
  const chosen = await chooseWorkspace({ required, manage: showWorkspaceGate });
  if (chosen && chosen.id !== state.workspace?.id) window.location.reload();
}

function followWorkspaceElsewhere() {
  // another page (any module) chose a workspace: this page's tracks and files belong to the old one
  watchWorkspace(() => state.workspace?.id, (workspace) => {
    if (!state.workspace && !workspace) return;
    if (workspace) {
      setStatus(`Workspace changed to ${workspace.name} in another page`, "busy");
      window.setTimeout(() => window.location.reload(), 600);
    } else {
      state.workspace = null;
      void openWorkspaceChooser({ required: true });
    }
  });
}

function showWorkspaceGate() {
  if (state.config?.localMode) return;
  document.body.classList.remove("workspace-active", "workspace-pending");
  document.body.classList.add("workspace-selecting");
  $("#close-workspace-gate").hidden = !state.workspace;
  $("#workspace-gate-status").textContent = state.workspace
    ? `Current workspace: ${state.workspace.name}`
    : "Select a Home workspace or create a shared workspace.";
  loadWorkspaceCatalog().catch((error) => {
    $("#workspace-gate-status").textContent = error.message;
  });
  window.setTimeout(() => ui.workspaceSearch.focus(), 0);
}

function closeWorkspaceGate() {
  if (!state.workspace) return;
  document.body.classList.remove("workspace-selecting", "workspace-pending");
  document.body.classList.add("workspace-active");
}

async function enterWorkspace(workspace) {
  $("#workspace-gate-status").textContent = `Opening ${workspace.name}...`;
  try {
    await fetchJSON(appURL("api/workspaces/select"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: workspace.id }),
    });
    announceWorkspace(workspace);
    window.location.reload();
  } catch (error) {
    $("#workspace-gate-status").textContent = error.message;
  }
}

async function createWorkspace(event) {
  event.preventDefault();
  const name = $("#workspace-create-name").value.trim();
  if (!name) return;
  $("#workspace-gate-status").textContent = `Creating ${name}...`;
  try {
    const { workspace } = await fetchJSON(appURL("api/workspaces"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }),
    });
    announceWorkspace(workspace);
    window.location.reload();
  } catch (error) {
    $("#workspace-gate-status").textContent = error.message;
  }
}

async function removeWorkspace(workspace) {
  const verb = workspace.kind === "home" ? "hide" : "delete";
  const detail = workspace.kind === "home" ? "The Home directory and files will not be deleted." : "Its saved Favorites will remain on disk but the workspace entry will be removed.";
  if (!window.confirm(`${verb[0].toUpperCase()}${verb.slice(1)} workspace “${workspace.name}”?\n\n${detail}`)) return;
  try {
    await fetchJSON(appURL(`api/workspaces/${encodeURIComponent(workspace.id)}`), { method: "DELETE" });
    if (state.workspace?.id === workspace.id) {
      state.workspace = null;
      announceWorkspace(null);
      document.body.classList.remove("workspace-active");
      document.body.classList.add("workspace-selecting");
    }
    await loadWorkspaceCatalog();
  } catch (error) {
    $("#workspace-gate-status").textContent = error.message;
  }
}

async function restoreHomeWorkspace(workspace) {
  try {
    await fetchJSON(appURL("api/workspaces/restore"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: workspace.id }),
    });
    await loadWorkspaceCatalog();
  } catch (error) {
    $("#workspace-gate-status").textContent = error.message;
  }
}

function bindWorkspaceEvents() {
  ui.workspaceSearch.addEventListener("input", renderWorkspaceCatalog);
  $("#workspace-create-form").addEventListener("submit", createWorkspace);
  $("#close-workspace-gate").addEventListener("click", closeWorkspaceGate);
  $("#workspace-button").addEventListener("click", () => openWorkspaceChooser());
}

async function initializeApplication() {
  bindWorkspaceEvents();
  // The workspace cookie is HttpOnly, so request the configuration alongside
  // the catalog instead of waiting a round trip; it is discarded (409) when no
  // workspace has been selected yet.
  const configRequest = fetchJSON(appURL("api/config"));
  configRequest.catch(() => {});
  const payload = await loadWorkspaceCatalog();
  if (!payload.localMode) followWorkspaceElsewhere();
  if (!payload.selected) {
    state.workspace = null;
    void openWorkspaceChooser({ required: true });
    return;
  }
  state.workspace = payload.selected;
  ui.workspaceName.textContent = state.workspace.name;
  document.body.classList.remove("workspace-pending", "workspace-selecting");
  document.body.classList.add("workspace-active");
  bindEvents();
  state.eventsBound = true;
  await initializeBrowser(configRequest);
}

async function initializeBrowser(configRequest) {
  setStatus("Reading local configuration...", "busy");
  state.config = await (configRequest || fetchJSON(appURL("api/config"))).catch(() => fetchJSON(appURL("api/config")));
  document.documentElement.classList.toggle("local-backend", Boolean(state.config.localMode));
  if (state.config.localMode) {
    $("#workspace-button").hidden = true;
    $("#shared-tracks-button").hidden = true; // the lab list lives on the server
    $("#file-source-title").textContent = "Open local files";
    $("#file-source-detail").textContent = "Browse files on this Mac without uploading";
    $("#file-dialog-kicker").textContent = "This Mac";
  }
  state.authenticatedUser = state.config.workspaceId || state.config.user || "workspace";
  $("#profile-list-owner").textContent = `SAVED FOR ${(state.config.user || "WORKSPACE").toLocaleUpperCase()}`;
  ui.appName.textContent = state.config.appName || "Genome Canvas";
  document.title = `${ui.appName.textContent} — Local genome browser`;

  ui.rootSelect.replaceChildren(...state.config.roots.map((root) => {
    const option = document.createElement("option");
    option.value = root.id;
    option.textContent = root.label;
    return option;
  }));
  const initialFileLocation = defaultFileLocation();
  state.currentRoot = initialFileLocation.root;
  state.currentPath = initialFileLocation.path;
  ui.rootSelect.value = initialFileLocation.root;

  const params = new URLSearchParams(window.location.search);
  let browserConfig;
  let initialGenome = state.config.defaultGenome || "hg38";
  if (params.has("session")) {
    setStatus("Restoring shared view...", "busy");
    try {
      browserConfig = await fetchJSON(appURL(`api/sessions/${encodeURIComponent(params.get("session"))}`));
      initialGenome = browserConfig.genome || browserConfig.reference?.id || initialGenome;
    } catch (error) {
      toast(`Could not restore shared view: ${error.message}`, "error");
    }
  }

  // ?locus=&genome=&highlight= links from the Omics Canvas pages (and genomecanvas:// links in the Mac app)
  const link = linkedView(params);
  if (!browserConfig && link.genome && [...ui.genome.options].some((option) => option.value === link.genome)) {
    initialGenome = link.genome;
  }
  if (!browserConfig) {
    browserConfig = {
      genome: initialGenome,
      locus: state.config.defaultLocus || "chr8:127,728,000-127,742,000",
      tracks: [],
    };
  }
  // a region opens directly; a gene name or rsID is searched once the browser is up
  const linkedLocusSearch = link.locus && !parseRegion(link.locus) ? link.locus : null;
  if (link.locus && !linkedLocusSearch) browserConfig.locus = link.locus;
  browserConfig = normalizeBrowserConfigURLs(browserConfig);
  const restoredHighlights = [...normalizeHighlights(browserConfig.genomeCanvasHighlights), ...link.highlights];
  const restoredCenterGuide = browserConfig.genomeCanvasCenterGuide === true;
  const restoredHighlightColor = normalizeHexColor(browserConfig.genomeCanvasHighlightColor, DEFAULT_HIGHLIGHT_COLOR);
  delete browserConfig.genomeCanvasHighlights;
  delete browserConfig.genomeCanvasCenterGuide;
  delete browserConfig.genomeCanvasHighlightColor;
  const deferredTracks = (browserConfig.tracks || []).filter(requiresCustomRenderer);
  if (deferredTracks.length) {
    browserConfig.tracks = browserConfig.tracks.filter((track) => !requiresCustomRenderer(track));
  }
  Object.assign(browserConfig, {
    ...(state.config.genomeList?.length ? {
      loadDefaultGenomes: false,
      genomeList: normalizeReferenceResources(state.config.genomeList, state.config, appBaseURL),
    } : {}),
    showNavigation: false,
    showIdeogram: true,
    showRuler: true,
    showSVGButton: false,
    showCenterGuideButton: false,
    showCenterGuide: false,
    showCursorTrackGuide: true,
    showTrackLabels: true,
    showSampleNames: true,
    showGearColumn: false,
    queryParametersSupported: false,
  });

  if (!window.igv?.createBrowser) throw new Error("IGV.js browser engine did not load");
  state.browser = await window.igv.createBrowser(ui.viewer, browserConfig);
  installTrackReorderUI();
  syncCanvasTheme();
  await state.browser.layoutChange?.();
  for (const trackConfig of deferredTracks) await loadConfiguredTrack(trackConfig);
  await loadLinkedTracks(link.tracks);
  state.highlights = restoredHighlights;
  state.centerGuide = restoredCenterGuide;
  state.browser.doShowCenterLine = restoredCenterGuide;
  state.browser.setCenterLineVisibility?.(restoredCenterGuide);
  $("#center-guide-button").setAttribute("aria-pressed", String(restoredCenterGuide));
  ui.highlightColor.value = restoredHighlightColor;
  $(".highlight-color span").style.background = restoredHighlightColor;
  setCurrentGenome(initialGenome);
  state.browser.on("locuschange", updateLocus);
  state.browser.on("trackremoved", syncTracks);
  state.browser.on("trackorderchanged", syncTracks);
  state.browser.on("trackdragend", syncTracks);
  state.browser.on("tracknamechange", keepTypedTrackName);
  installLocusCompareMenus();
  applyLoadedTrackStyles();
  installHighlightUI();
  updateLocus();
  syncTracks();
  ui.loading.classList.add("hidden");
  if (linkedLocusSearch) await searchLocation(linkedLocusSearch);
  setStatus("Ready");
}

async function fetchJSON(url, options) {
  const response = await fetch(url, options);
  let payload;
  try {
    payload = await response.json();
  } catch {
    payload = null;
  }
  if (!response.ok) throw new Error(payload?.error || `${response.status} ${response.statusText}`);
  return payload;
}

const FILE_LOCATION_HISTORY_PREFIX = "genome-canvas:last-server-location:";
const RAIL_COLLAPSED_KEY = "genome-canvas:rail-collapsed";
const THEME_KEY = "genome-canvas:theme";
// Set by bindEvents; the native macOS client also drives it through the bridge.
let applyThemeFromHost = null;

function fileLocationHistoryKey() {
  return `${FILE_LOCATION_HISTORY_PREFIX}${state.authenticatedUser || "genome"}`;
}

function readFileLocationHistory() {
  try {
    const location = JSON.parse(window.localStorage.getItem(fileLocationHistoryKey()));
    const rootExists = state.config.roots.some((root) => root.id === location?.root);
    if (rootExists && typeof location.path === "string") return location;
  } catch {
    // Ignore disabled storage and malformed values.
  }
  return null;
}

function rememberFileLocation(root, path) {
  try {
    window.localStorage.setItem(fileLocationHistoryKey(), JSON.stringify({ root, path }));
  } catch {
    // File browsing still works when browser storage is unavailable.
  }
}

function clearFileLocationHistory() {
  try {
    window.localStorage.removeItem(fileLocationHistoryKey());
  } catch {
    // Ignore disabled browser storage.
  }
}

function defaultFileLocation() {
  const configuredRoot = state.config.roots.some((root) => root.id === state.config.defaultFileRoot)
    ? state.config.defaultFileRoot
    : state.config.roots[0]?.id || "";
  return { root: configuredRoot, path: state.config.defaultFilePath || "" };
}

async function openFileBrowser() {
  state.selectedFiles.clear();
  updateSelectionSummary();
  showDialog("file-dialog");
  const remembered = readFileLocationHistory();
  const fallback = defaultFileLocation();
  const location = remembered || fallback;
  ui.rootSelect.value = location.root;
  const loaded = await loadDirectory(location.root, location.path);
  if (loaded === false && remembered) {
    clearFileLocationHistory();
    ui.rootSelect.value = fallback.root;
    await loadDirectory(fallback.root, fallback.path);
  }
}

// true when listed, false on an error, null when a newer listing was asked for meanwhile (only the latest renders)
let directoryRequest = 0;

async function loadDirectory(root, path) {
  const request = ++directoryRequest;
  state.currentRoot = root;
  state.currentPath = path;
  state.currentFileEntries = [];
  updateSelectionSummary();
  ui.fileBrowser.innerHTML = `<div class="browser-message"><div><b>G</b><span>Reading ${state.config.localMode ? "local" : "server"} directory...</span></div></div>`;
  try {
    const payload = await fetchJSON(`${appURL("api/files")}?root=${encodeURIComponent(root)}&path=${encodeURIComponent(path)}`);
    if (request !== directoryRequest) return null;
    state.currentPath = payload.path;
    ui.rootSelect.value = root;
    rememberFileLocation(root, payload.path);
    renderBreadcrumbs(payload.path);
    renderFileRows(payload.entries);
    return true;
  } catch (error) {
    if (request !== directoryRequest) return null;
    state.currentFileEntries = [];
    updateSelectionSummary();
    ui.fileBrowser.innerHTML = `<div class="browser-message"><div><b>!</b><span>${escapeHTML(error.message)}</span></div></div>`;
    return false;
  }
}

function renderBreadcrumbs(path) {
  ui.breadcrumbs.replaceChildren();
  const root = state.config.roots.find((item) => item.id === state.currentRoot);
  ui.serverPath.value = path ? `/${path.replace(/^\/+/, "")}` : "/";
  const parts = path ? path.split("/") : [];
  const labels = [root?.label || "Data", ...parts];
  labels.forEach((label, index) => {
    if (index > 0) {
      const divider = document.createElement("i");
      divider.textContent = "/";
      ui.breadcrumbs.append(divider);
    }
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = label;
    button.addEventListener("click", () => loadDirectory(state.currentRoot, parts.slice(0, index).join("/")));
    ui.breadcrumbs.append(button);
  });
}

function renderFileRows(entries) {
  state.currentFileEntries = [...entries];
  ui.fileBrowser.replaceChildren();
  const head = document.createElement("div");
  head.className = "file-table-head";
  head.innerHTML = "<span></span><span>NAME</span><span>FORMAT</span><span>SIZE</span><span>MODIFIED</span>";
  ui.fileBrowser.append(head);

  if (!entries.length) {
    const empty = document.createElement("div");
    empty.className = "browser-message";
    empty.innerHTML = "<div><b>∅</b><span>No supported track files were found in this directory</span></div>";
    ui.fileBrowser.append(empty);
    updateSelectionSummary();
    return;
  }

  entries.forEach((entry) => {
    const row = document.createElement("div");
    row.className = "file-row";
    if (entry.kind === "file" && state.selectedFiles.has(`${state.currentRoot}:${entry.path}`)) row.classList.add("selected");

    const checkSlot = document.createElement("span");
    if (entry.kind === "file") {
      const check = document.createElement("input");
      check.className = "file-check";
      check.type = "checkbox";
      check.checked = state.selectedFiles.has(`${state.currentRoot}:${entry.path}`);
      check.setAttribute("aria-label", `Select ${entry.name}`);
      check.addEventListener("change", () => toggleFile(entry, check.checked, row));
      checkSlot.append(check);
    }

    const nameButton = document.createElement("button");
    nameButton.type = "button";
    nameButton.className = "file-name-button";
    const icon = document.createElement("span");
    icon.className = `file-icon ${entry.kind === "directory" ? "folder" : ""} ${entry.symlink ? "symlink" : ""}`.trim();
    icon.textContent = entry.symlink ? "LINK" : entry.kind === "directory" ? "DIR" : entry.format.toUpperCase().slice(0, 5);
    const name = document.createElement("strong");
    name.textContent = entry.name;
    nameButton.append(icon, name);
    if (entry.kind === "directory") nameButton.addEventListener("click", () => loadDirectory(state.currentRoot, entry.path));
    else nameButton.addEventListener("click", () => {
      const check = $(".file-check", row);
      check.checked = !check.checked;
      toggleFile(entry, check.checked, row);
    });

    const format = document.createElement("small");
    format.textContent = entry.kind === "directory"
      ? entry.symlink ? "Symlink folder" : "Folder"
      : [entry.format, entry.indexed ? "indexed" : "", entry.symlink ? "symlink" : ""].filter(Boolean).join(" · ");
    if (entry.indexed) format.className = "file-index";
    const size = document.createElement("small");
    size.textContent = entry.kind === "directory" ? "—" : humanSize(entry.size);
    const modified = document.createElement("small");
    modified.textContent = humanDate(entry.modified);
    row.append(checkSlot, nameButton, format, size, modified);
    ui.fileBrowser.append(row);
  });
  updateSelectionSummary();
}

function toggleFile(entry, checked, row) {
  const key = `${state.currentRoot}:${entry.path}`;
  if (checked) state.selectedFiles.set(key, { root: state.currentRoot, ...entry });
  else state.selectedFiles.delete(key);
  row.classList.toggle("selected", checked);
  updateSelectionSummary();
}

function updateSelectionSummary() {
  const count = state.selectedFiles.size;
  const visibleFiles = state.currentFileEntries.filter((entry) => entry.kind === "file");
  const selectedVisible = visibleFiles.filter((entry) => state.selectedFiles.has(`${state.currentRoot}:${entry.path}`)).length;
  ui.selectionSummary.textContent = count ? `${count} file${count === 1 ? "" : "s"} selected` : "No files selected";
  ui.loadSelected.disabled = count === 0;
  ui.selectAllFiles.disabled = visibleFiles.length === 0 || selectedVisible === visibleFiles.length;
  ui.clearSelectedFiles.disabled = count === 0;
}

function selectAllVisibleFiles() {
  for (const entry of state.currentFileEntries) {
    if (entry.kind !== "file") continue;
    state.selectedFiles.set(`${state.currentRoot}:${entry.path}`, { root: state.currentRoot, ...entry });
  }
  renderFileRows(state.currentFileEntries);
}

function clearSelectedFiles() {
  state.selectedFiles.clear();
  renderFileRows(state.currentFileEntries);
}

async function loadSelectedFiles() {
  await loadServerFiles([...state.selectedFiles.values()], ui.loadSelected, "file-dialog");
}

// Server files ({root, path, name}) from the file browser or the shared track list, and tracksets ({trackset}).
// The genome in view is recorded with each file on the shared list. A file that says it is on another build
// (its header or name: /api/track's `build`) is offered a liftover first.
async function loadServerFiles(selected, button, dialogId) {
  if (!selected.length) return;
  button.disabled = true;
  setStatus(`Loading ${selected.length} item${selected.length === 1 ? "" : "s"}...`, "busy");
  let loaded = 0, skipped = 0;
  const failures = [];
  const choices = { all: null, many: selected.filter((item) => !item.trackset).length > 1 };

  for (const file of selected) {
    try {
      if (file.trackset) {
        await loadTrackset(file.trackset);
        loaded += 1;
        continue;
      }
      let payload = await fetchTrackPayload(file.root, file.path);
      if (payload.kind === "reference") {
        const reference = normalizeReferenceURLs(payload.reference);
        await loadGenome(reference, reference.name);
      } else {
        const decision = await checkTrackBuild(payload, file, choices);
        if (decision === "skip") { skipped += 1; continue; }
        if (decision && decision.payload) payload = decision.payload;
        await loadConfiguredTrack(payload.track);
      }
      loaded += 1;
    } catch (error) {
      failures.push(`${file.name || file.trackset?.name}: ${error.message}`);
    }
  }
  button.disabled = false;
  closeDialog(dialogId);
  syncTracks();
  const skippedText = skipped ? `; ${skipped} skipped` : "";
  if (failures.length) {
    toast(`Loaded ${loaded}${skippedText}; ${failures.length} failed. ${failures[0]}`, "error");
    setStatus("Some tracks failed to load", "error");
  } else {
    toast(`Loaded ${loaded} item${loaded === 1 ? "" : "s"}${skippedText}`);
    setStatus("Ready");
  }
}

function fetchTrackPayload(root, path) {
  return fetchJSON(`${appURL("api/track")}?root=${encodeURIComponent(root)}&path=${encodeURIComponent(path)}&genome=${encodeURIComponent(state.currentGenome)}`);
}

// ---------------------------------------------------------------- genome builds and liftover
// UCSC names, as the server's liftover.py: the view's genome and a file's build compare by these.
const BUILD_ALIASES = {
  hg19: "hg19", grch37: "hg19", b37: "hg19", hg38: "hg38", grch38: "hg38", hg18: "hg18", hs1: "hs1", chm13: "hs1",
  mm10: "mm10", grcm38: "mm10", mm39: "mm39", grcm39: "mm39", mm9: "mm9",
};
const canonicalBuild = (name) => BUILD_ALIASES[String(name || "").toLowerCase().split(".")[0].replace(/[^a-z0-9]/g, "")] || null;

// "load" | "skip" | {payload} (the converted file's track)
async function checkTrackBuild(payload, file, choices) {
  const view = canonicalBuild(state.currentGenome), build = payload.build;
  if (!build || !view || build.build === view) return "load";
  const choice = choices.all || await askAboutBuild(payload, file, view, choices.many);
  if (choice.all) choices.all = { action: choice.action };
  if (choice.action !== "convert") return choice.action;
  if (build.liftover) return "load";  // not convertible: "do the same" falls back to loading it
  const job = await runLiftover({ root: payload.file.root, path: payload.file.path, from: build.build, to: view, name: file.name });
  return { payload: await fetchTrackPayload(job.file.root, job.file.path) };
}

function askAboutBuild(payload, file, view, many) {
  const build = payload.build, dialog = $("#build-dialog");
  $("#build-title").textContent = `${build.build} file in a ${view} view`;
  $("#build-message").textContent = `“${file.name || payload.track.name}” looks like it is on ${build.build}, but the view is ${view}. Its features would land in the wrong places.`;
  $("#build-evidence").textContent = `How we know: ${build.evidence}.`;
  const convert = $("#build-convert");
  convert.textContent = `Convert to ${view}`;
  convert.disabled = Boolean(build.liftover);
  $("#build-note").textContent = build.liftover
    ? `It cannot be converted here: ${build.liftover}.`
    : `Converting writes a ${view} copy to the Genome Canvas data folder (the original is not changed) and loads it; a file converted before opens right away.`;
  $("#build-all-row").hidden = !many;
  $("#build-all").checked = false;
  return new Promise((resolve) => {
    const done = (action) => {
      dialog.querySelectorAll("[value]").forEach((element) => { element.onclick = null; });
      dialog.removeEventListener("close", onClose);
      if (dialog.open) dialog.close();
      resolve({ action, all: $("#build-all").checked });
    };
    const onClose = () => done("skip");
    dialog.querySelectorAll("button[value]").forEach((element) => { element.onclick = (event) => { event.preventDefault(); done(element.value); }; });
    dialog.addEventListener("close", onClose);
    showDialog("build-dialog");
  });
}

// Convert a server file; resolves with the finished job ({file: {root, path}}). Progress shows in the status bar.
async function runLiftover({ root, path, from, to, name }, onUpdate) {
  let { job } = await fetchJSON(appURL("api/liftover/files"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ root, path, from, to }),
  });
  const started = Date.now();
  while (job.status === "queued" || job.status === "running") {
    setStatus(`${job.message} — ${name || job.name} (${Math.round((Date.now() - started) / 1000)} s)`, "busy");
    onUpdate?.(job);
    await new Promise((resolve) => window.setTimeout(resolve, 1200));
    ({ job } = await fetchJSON(appURL(`api/liftover/jobs/${job.id}`)));
  }
  onUpdate?.(job);
  if (job.status !== "done" || !job.file) throw new Error(job.message || "Conversion failed");
  return job;
}

// ---------------------------------------------------------------- tracksets
// Named groups of shared server files (server: /api/tracksets), listed in Shared tracks for everyone. "overlay"
// draws signal files in one IGV merged track (layered, half transparent, in each file's color); "separate" loads
// each file as its own track.
const LAYER_COLORS = ["rgb(255,128,128)", "rgb(255,212,128)", "rgb(120,235,204)", "rgb(128,212,255)", "rgb(128,128,255)",
  "rgb(212,128,255)", "rgb(255,128,212)", "rgb(160,160,160)", "rgb(180,200,120)", "rgb(240,160,90)"];

async function loadTrackset(set) {
  const members = set.members.filter((member) => !member.missing);
  const view = canonicalBuild(state.currentGenome);
  if (set.genome && view && canonicalBuild(set.genome) && canonicalBuild(set.genome) !== view
      && !window.confirm(`“${set.name}” is a ${set.genome} trackset and the view is ${view}. Load it anyway?`)) {
    throw new Error(`skipped (${set.genome})`);
  }
  if (set.mode !== "overlay") {
    for (const member of members) {
      const payload = await fetchTrackPayload(member.root, member.path);
      await loadConfiguredTrack({ ...payload.track, name: member.name || payload.track.name, ...(member.color ? { color: member.color } : {}) });
    }
    return;
  }
  const payloads = await Promise.all(members.map((member) => fetchTrackPayload(member.root, member.path)));
  const tracks = payloads.map((payload, index) => decorateTrack(normalizeTrackURLs({
    ...payload.track,
    type: "wig",
    name: members[index].name || payload.track.name,
    color: members[index].color || LAYER_COLORS[index % LAYER_COLORS.length],
    genomeCanvasAutoColor: false,
    gradientFillOpacity: 0.9,  // layers are drawn half transparent: a fuller fill keeps narrow peaks visible
  })));
  await loadConfiguredTrack({
    type: "merged",
    name: set.name,
    height: 120,
    alpha: 0.5,
    autoscale: true,
    color: tracks[0]?.color,
    genomeCanvasAutoColor: false,
    genomeCanvasTrackset: set.id,
    tracks,
  });
}

// ---------------------------------------------------------------- shared tracks
// Every server file any workspace has loaded from a shared data root (server: /api/shared-tracks), so others
// load it without looking for its path. The server drops files that are gone and dates rewritten ones.

const sharedKey = (item) => `${item.root}:${item.path}`;

async function openSharedTracks() {
  state.selectedShared.clear();
  ui.sharedGenomeLabel.textContent = state.currentGenome;
  updateSharedSelection();
  showDialog("shared-dialog");
  await loadSharedTracks(false);
}

async function loadSharedTracks(refresh) {
  ui.sharedBrowser.innerHTML = '<div class="browser-message"><div><b>G</b><span>Reading the shared track list...</span></div></div>';
  try {
    const [payload, sets] = await Promise.all([
      fetchJSON(`${appURL("api/shared-tracks")}${refresh ? "?refresh=1" : ""}`),
      fetchJSON(appURL("api/tracksets")).catch(() => ({ tracksets: [] })),
    ]);
    state.sharedTracks = payload.tracks || [];
    state.tracksets = sets.tracksets || [];
    const known = new Set([...state.sharedTracks.map(sharedKey), ...state.tracksets.map((set) => `set:${set.id}`)]);
    for (const key of [...state.selectedShared.keys()]) if (!known.has(key)) state.selectedShared.delete(key);
    renderSharedTracks();
  } catch (error) {
    state.sharedTracks = [];
    ui.sharedBrowser.innerHTML = `<div class="browser-message"><div><b>!</b><span>${escapeHTML(error.message)}</span></div></div>`;
    updateSharedSelection();
  }
}

// root:path of the server files shown now, from their /data/[<workspace>/]<root>/<path> URLs
function serverFilesInView() {
  const keys = new Set();
  const tracks = trackViews().flatMap((view) => [view.track, ...(view.track?.type === "merged" ? view.track.tracks || [] : [])]);
  for (const track of tracks) {
    const file = serverFileOfTrack(track);
    if (file) keys.add(sharedKey(file));
  }
  return keys;
}

// files inside a trackset are listed in it (expand it), not again on their own
function tracksetMemberKeys() {
  return new Set((state.tracksets || []).flatMap((set) => set.members.map(sharedKey)));
}

function visibleTracksets() {
  const query = ui.sharedSearch.value.trim().toLowerCase();
  const view = canonicalBuild(state.currentGenome);
  const inView = ui.sharedNewOnly.checked ? serverFilesInView() : new Set();
  const layeredInView = new Set(trackViews().map((item) => item.track?.config?.genomeCanvasTrackset).filter(Boolean));
  return (state.tracksets || []).filter((set) => {
    if (ui.sharedNewOnly.checked && (layeredInView.has(set.id) || set.members.every((member) => inView.has(sharedKey(member))))) return false;
    if (ui.sharedGenomeOnly.checked && set.genome && canonicalBuild(set.genome) !== view) return false;
    if (!query) return true;
    return [set.name, set.description, set.ownerName, set.genome, set.mode, ...set.members.flatMap((member) => [member.name, member.path])]
      .join(" ").toLowerCase().includes(query);
  });
}

function visibleSharedTracks() {
  const query = ui.sharedSearch.value.trim().toLowerCase();
  const genomeOnly = ui.sharedGenomeOnly.checked;
  const inView = ui.sharedNewOnly.checked ? serverFilesInView() : new Set();
  const members = tracksetMemberKeys();
  return state.sharedTracks.filter((item) => {
    if (inView.has(sharedKey(item)) || members.has(sharedKey(item))) return false;
    if (genomeOnly && item.kind !== "reference" && item.genomes.length && !item.genomes.includes(state.currentGenome)) return false;
    if (!query) return true;
    return [item.name, item.path, item.format, item.rootLabel, item.ownerName, ...item.users, ...item.genomes]
      .join(" ").toLowerCase().includes(query);
  });
}

function sharedFolder(item) {
  const folder = item.path.split("/").slice(0, -1).join("/");
  return `${item.rootLabel} · /${folder}`;
}

function renderSharedTracks() {
  const shown = visibleSharedTracks(), sets = visibleTracksets();
  ui.sharedBrowser.replaceChildren();
  const head = document.createElement("div");
  head.className = "file-table-head shared-row";
  head.innerHTML = "<span></span><span>NAME</span><span>FORMAT</span><span>LOADED BY</span><span>MODIFIED</span>";
  ui.sharedBrowser.append(head);
  for (const set of sets) renderTracksetRow(set);
  if (!shown.length && !sets.length) {
    const empty = document.createElement("div");
    empty.className = "browser-message";
    const filtered = state.sharedTracks.length > 0;
    empty.innerHTML = `<div><b>∅</b><span>${filtered
      ? `No shared track matches${ui.sharedGenomeOnly.checked ? ` for ${escapeHTML(state.currentGenome)}` : ""}${ui.sharedNewOnly.checked ? " that is not in this view already" : ""}.`
      : "Nothing shared yet: server files that anyone loads show up here."}</span></div>`;
    ui.sharedBrowser.append(empty);
    updateSharedSelection();
    return;
  }
  for (const item of shown) renderSharedFileRow(item);
  updateSharedSelection();
}

function sharedCheck(key, value, row, label) {
  const check = document.createElement("input");
  check.className = "file-check";
  check.type = "checkbox";
  check.checked = state.selectedShared.has(key);
  check.setAttribute("aria-label", `Select ${label}`);
  row.classList.toggle("selected", check.checked);
  const toggle = (checked) => {
    if (checked) state.selectedShared.set(key, value);
    else state.selectedShared.delete(key);
    check.checked = checked;
    row.classList.toggle("selected", checked);
    updateSharedSelection();
  };
  check.addEventListener("change", () => toggle(check.checked));
  return { check, toggle };
}

function renderTracksetRow(set) {
  const key = `set:${set.id}`, open = state.openTracksets.has(set.id);
  const row = document.createElement("div");
  row.className = "file-row shared-row trackset-row";
  const checkSlot = document.createElement("span");
  const { check, toggle } = sharedCheck(key, { trackset: set, name: set.name }, row, set.name);
  checkSlot.append(check);
  const nameCell = document.createElement("span");
  nameCell.className = "trackset-name-cell";
  const expand = document.createElement("button");
  expand.type = "button";
  expand.className = `icon-button ghost small trackset-toggle${open ? " open" : ""}`;
  expand.title = `${open ? "Hide" : "Show"} its ${set.members.length} files`;
  expand.setAttribute("aria-expanded", String(open));
  expand.innerHTML = '<svg class="icon"><use href="#i-chevron-right"/></svg>';
  expand.addEventListener("click", () => {
    if (open) state.openTracksets.delete(set.id); else state.openTracksets.add(set.id);
    renderSharedTracks();
  });
  const nameButton = document.createElement("button");
  nameButton.type = "button";
  nameButton.className = "file-name-button";
  nameButton.title = set.description || set.name;
  const icon = document.createElement("span");
  icon.className = `file-icon trackset-icon${set.mode === "overlay" ? " layered" : ""}`;
  icon.textContent = set.mode === "overlay" ? "LAYER" : "SET";
  const label = document.createElement("span");
  label.className = "shared-name";
  const name = document.createElement("strong");
  name.textContent = set.name;
  const detail = document.createElement("small");
  const missing = set.members.filter((member) => member.missing).length;
  detail.textContent = [set.description || `${set.members.length} files`, missing ? `${missing} missing` : ""].filter(Boolean).join(" · ");
  label.append(name, detail);
  nameButton.append(icon, label);
  nameButton.addEventListener("click", () => toggle(!check.checked));
  nameCell.append(expand, nameButton);

  const format = document.createElement("small");
  format.textContent = [`${set.members.length} ${set.mode === "overlay" ? "layered" : "tracks"}`, set.genome].filter(Boolean).join(" · ");
  const by = document.createElement("small");
  by.textContent = set.mine ? "you" : set.ownerName || "?";
  const modifiedCell = document.createElement("span");
  modifiedCell.className = "shared-modified";
  const modified = document.createElement("small");
  modified.textContent = String(set.updatedAt || "").slice(0, 10);
  modifiedCell.append(modified);
  if (set.mayChange) {  // its maker, whose workspace it is, an administrator
    const edit = document.createElement("button");
    edit.type = "button";
    edit.className = "secondary-button small trackset-edit";
    edit.textContent = "Edit";
    edit.title = "Rename it, change its files, colors or display, or delete it";
    edit.addEventListener("click", () => openTracksetEditor(set));
    modifiedCell.append(edit);
  }
  row.append(checkSlot, nameCell, format, by, modifiedCell);
  ui.sharedBrowser.append(row);
  if (!open) return;
  set.members.forEach((member, index) => {
    const item = state.sharedTracks.find((entry) => sharedKey(entry) === sharedKey(member))
      || { ...member, kind: "track", genomes: set.genome ? [set.genome] : [], users: [], loads: 0, rootLabel: member.rootLabel,
        ownerName: set.ownerName, mine: false, createdAt: "", modified: null, size: 0 };
    const child = renderSharedFileRow({ ...item, name: member.name || item.name }, member.missing);
    child.classList.add("trackset-member");
    if (set.mode === "overlay") child.style.setProperty("--layer", member.color || LAYER_COLORS[index % LAYER_COLORS.length]);
  });
}

function renderSharedFileRow(item, missing = false) {
  {
    const key = sharedKey(item);
    const row = document.createElement("div");
    row.className = "file-row shared-row";
    row.classList.toggle("selected", state.selectedShared.has(key));
    const checkSlot = document.createElement("span");
    const check = document.createElement("input");
    check.className = "file-check";
    check.type = "checkbox";
    check.checked = state.selectedShared.has(key);
    check.setAttribute("aria-label", `Select ${item.name}`);
    const toggle = (checked) => {
      if (checked) state.selectedShared.set(key, item);
      else state.selectedShared.delete(key);
      check.checked = checked;
      row.classList.toggle("selected", checked);
      updateSharedSelection();
    };
    check.addEventListener("change", () => toggle(check.checked));
    checkSlot.append(check);

    const nameButton = document.createElement("button");
    nameButton.type = "button";
    nameButton.className = "file-name-button";
    nameButton.title = `${item.rootLabel}: /${item.path}`;
    const icon = document.createElement("span");
    icon.className = "file-icon";
    icon.textContent = item.kind === "reference" ? "REF" : item.format.toUpperCase().slice(0, 5);
    const label = document.createElement("span");
    label.className = "shared-name";
    const name = document.createElement("strong");
    name.textContent = item.name;
    const folder = document.createElement("small");
    folder.textContent = sharedFolder(item);
    label.append(name, folder);
    nameButton.append(icon, label);
    nameButton.addEventListener("click", () => toggle(!check.checked));

    const format = document.createElement("small");
    format.textContent = [item.kind === "reference" ? "reference" : item.format, ...item.genomes].join(" · ");
    const by = document.createElement("small");
    const others = item.users.filter((user) => user !== item.ownerName);
    by.textContent = `${item.mine ? "you" : item.ownerName || "saved view"}${others.length ? ` + ${others.length}` : ""}`;
    by.title = item.users.length ? `Loaded by ${item.users.join(", ")} (${item.loads} time${item.loads === 1 ? "" : "s"})` : "";
    const modifiedCell = document.createElement("span");
    modifiedCell.className = "shared-modified";
    const modified = document.createElement("small");
    modified.textContent = humanDate(item.modified);
    modified.title = `${humanSize(item.size)} · first shared ${item.createdAt.slice(0, 10)}`;
    modifiedCell.append(modified);
    if (item.removable) {
      const unshare = document.createElement("button");
      unshare.type = "button";
      unshare.className = "icon-button ghost small";
      unshare.title = item.mine ? "Take it off the shared list (shared again when you load it again)"
        : "Take it off the shared list: it came from a saved view, so it is in no workspace (shared again when someone loads it)";
      unshare.setAttribute("aria-label", `Stop sharing ${item.name}`);
      unshare.innerHTML = '<svg class="icon"><use href="#i-x"/></svg>';
      unshare.addEventListener("click", () => unshareTrack(item));
      modifiedCell.append(unshare);
    }
    row.append(checkSlot, nameButton, format, by, modifiedCell);
    if (missing) { row.classList.add("missing"); check.disabled = true; modified.textContent = "file missing"; }
    ui.sharedBrowser.append(row);
    return row;
  }
}

function updateSharedSelection() {
  const count = state.selectedShared.size;
  const shown = visibleSharedTracks();
  const files = [...state.selectedShared.values()].filter((item) => !item.trackset && item.kind !== "reference");
  ui.sharedSelectionSummary.textContent = count ? `${count} selected` : "No tracks selected";
  ui.loadShared.disabled = count === 0;
  ui.sharedSelectAll.disabled = !shown.length || shown.every((item) => state.selectedShared.has(sharedKey(item)));
  ui.sharedClear.disabled = count === 0;
  $("#shared-trackset-button").disabled = files.length < 1;
  $("#shared-trackset-button").title = files.length ? `Group the ${files.length} selected file${files.length === 1 ? "" : "s"} as a trackset, shared with the lab` : "Select files to group them as a trackset";
}

async function unshareTrack(item) {
  if (!window.confirm(`Take ${item.name} off the shared list? The file is not changed.`)) return;
  try {
    await fetchJSON(appURL("api/shared-tracks/hide"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ root: item.root, path: item.path }),
    });
    state.selectedShared.delete(sharedKey(item));
    state.sharedTracks = state.sharedTracks.filter((entry) => sharedKey(entry) !== sharedKey(item));
    renderSharedTracks();
  } catch (error) {
    toast(error.message, "error");
  }
}

async function loadSelectedSharedTracks() {
  await loadServerFiles([...state.selectedShared.values()], ui.loadShared, "shared-dialog");
}

function tracksetFromSharedSelection() {
  const files = [...state.selectedShared.values()].filter((item) => !item.trackset && item.kind !== "reference");
  openTracksetEditor(null, files.map((item) => ({ root: item.root, path: item.path, name: item.name, format: item.format })));
}

// ---------------------------------------------------------------- trackset editor
// A new trackset from files picked in Shared tracks or the server tracks in view, or an existing one (its owner).

function openTracksetEditor(set = null, members = null, mode = null) {
  state.editingTrackset = {
    id: set?.id || null,
    // an existing trackset keeps its own genome (saving it while another genome is in view must not move it)
    genome: set ? String(set.genome || "") : null,
    members: (members || set?.members || []).map((member, index) => ({
      root: member.root, path: member.path, name: member.name || member.path.split("/").pop(), color: member.color || "",
      format: member.format || "", fallback: LAYER_COLORS[index % LAYER_COLORS.length],
    })),
  };
  $("#trackset-title").textContent = set ? "Edit trackset" : "New trackset";
  $("#trackset-name").value = set?.name || "";
  $("#trackset-description").value = set?.description || "";
  const chosen = mode || set?.mode || (state.editingTrackset.members.every((member) => isSignalFormat(member)) && state.editingTrackset.members.length > 1 ? "overlay" : "separate");
  $$('input[name="trackset-mode"]').forEach((input) => { input.checked = input.value === chosen; });
  $("#trackset-delete").hidden = !set;
  $("#trackset-error").hidden = true;
  $("#trackset-add-search").value = "";
  renderTracksetMembers();
  showDialog("trackset-dialog");
  if (!state.sharedTracks?.length) {  // the files that can be added: the lab's shared tracks
    fetchJSON(appURL("api/shared-tracks")).then((payload) => { state.sharedTracks = payload.tracks || []; renderTracksetAdd(); }).catch(() => {});
  }
  $("#trackset-name").focus();
}

function isSignalFormat(member) {
  const format = String(member.format || "").toLowerCase();
  return ["bigwig", "bedgraph", "wig", "tdf"].includes(format) || /\.(bw|bigwig|bedgraph|wig)(\.gz)?$/i.test(member.path);
}

function tracksetMode() {
  return $('input[name="trackset-mode"]:checked')?.value || "separate";
}

function renderTracksetMembers() {
  const list = $("#trackset-members"), editing = state.editingTrackset, overlay = tracksetMode() === "overlay";
  list.replaceChildren();
  editing.members.forEach((member, index) => {
    const item = document.createElement("li");
    item.className = "trackset-member-row";
    const color = document.createElement("input");
    color.type = "color";
    color.value = toHexColor(member.color || member.fallback);
    color.title = "Color of this layer";
    color.hidden = !overlay;
    color.addEventListener("input", () => { member.color = color.value; });
    const name = document.createElement("input");
    name.value = member.name;
    name.maxLength = 120;
    name.setAttribute("aria-label", "Track name");
    name.addEventListener("input", () => { member.name = name.value; });
    const path = document.createElement("small");
    path.textContent = `\u200e/${member.path}\u200e`;  // drawn right to left (the end shows); marks keep the slash first
    path.title = `/${member.path}`;
    const copy = document.createElement("span");
    copy.className = "trackset-member-copy";
    copy.append(name, path);
    const up = document.createElement("button");
    up.type = "button";
    up.className = "icon-button ghost small";
    up.title = "Move up";
    up.textContent = "↑";
    up.disabled = index === 0;
    up.addEventListener("click", () => { editing.members.splice(index - 1, 0, ...editing.members.splice(index, 1)); renderTracksetMembers(); });
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "icon-button ghost small";
    remove.title = "Take it out of the trackset";
    remove.innerHTML = '<svg class="icon"><use href="#i-x"/></svg>';
    remove.addEventListener("click", () => { editing.members.splice(index, 1); renderTracksetMembers(); });
    item.append(color, copy, up, remove);
    list.append(item);
  });
  const notSignal = editing.members.filter((member) => !isSignalFormat(member)).length;
  $("#trackset-member-note").textContent = overlay && notSignal
    ? `${notSignal} file${notSignal === 1 ? " is" : "s are"} not signal (bigWig, bedGraph): show them as separate tracks`
    : `${editing.members.length} file${editing.members.length === 1 ? "" : "s"}${overlay ? " · pick each layer's color" : ""}`;
  renderTracksetAdd();
}

function addTracksetMembers(files) {
  const editing = state.editingTrackset;
  const have = new Set(editing.members.map(sharedKey));
  let added = 0;
  for (const file of files) {
    if (have.has(sharedKey(file))) continue;
    have.add(sharedKey(file));
    editing.members.push({ root: file.root, path: file.path, name: file.name || file.path.split("/").pop(), color: file.color || "",
      format: file.format || "", fallback: LAYER_COLORS[editing.members.length % LAYER_COLORS.length] });
    added += 1;
  }
  renderTracksetMembers();
  return added;
}

// shared files matching the search (not yet in the set), each added with a click
function renderTracksetAdd() {
  const list = $("#trackset-add-results");
  const editing = state.editingTrackset;
  const query = $("#trackset-add-search").value.trim().toLowerCase();
  if (!editing || !query) { list.hidden = true; list.replaceChildren(); return; }
  const have = new Set(editing.members.map(sharedKey));
  const words = query.split(/\s+/);
  const matches = (state.sharedTracks || []).filter((item) => item.kind !== "reference" && !have.has(sharedKey(item))
    && words.every((word) => `${item.name} ${item.rootLabel} ${item.path}`.toLowerCase().includes(word))).slice(0, 40);
  list.replaceChildren();
  list.hidden = false;
  if (!matches.length) {
    const empty = document.createElement("li");
    empty.className = "trackset-add-empty";
    empty.textContent = state.sharedTracks?.length ? "No shared file matches (load a file once to share it)" : "Reading the shared tracks…";
    list.append(empty);
    return;
  }
  for (const item of matches) {
    const row = document.createElement("li");
    const button = document.createElement("button");
    button.type = "button";
    button.className = "trackset-add-item";
    button.title = `Add ${item.name}`;
    const icon = document.createElement("span");
    icon.className = "file-icon";
    icon.textContent = String(item.format || "").toUpperCase().slice(0, 5);
    const label = document.createElement("span");
    label.className = "shared-name";
    const name = document.createElement("strong");
    name.textContent = item.name;
    const folder = document.createElement("small");
    folder.textContent = sharedFolder(item);
    label.append(name, folder);
    const plus = document.createElement("span");
    plus.className = "trackset-add-plus";
    plus.textContent = "+ Add";
    button.append(icon, label, plus);
    button.addEventListener("click", () => addTracksetMembers([item]));
    row.append(button);
    list.append(row);
  }
}

function toHexColor(color) {
  const match = String(color).match(/rgba?\((\d+),\s*(\d+),\s*(\d+)/);
  if (match) return "#" + match.slice(1, 4).map((value) => Number(value).toString(16).padStart(2, "0")).join("");
  return /^#[0-9a-f]{6}$/i.test(color) ? color : "#7f8c99";
}

async function saveTrackset(event) {
  event.preventDefault();
  const editing = state.editingTrackset, overlay = tracksetMode() === "overlay";
  const body = {
    name: $("#trackset-name").value.trim(),
    description: $("#trackset-description").value.trim(),
    mode: tracksetMode(),
    genome: editing.id ? editing.genome : state.currentGenome,
    members: editing.members.map((member) => ({ root: member.root, path: member.path, name: member.name.trim(),
      ...(overlay ? { color: member.color || toHexColor(member.fallback) } : member.color ? { color: member.color } : {}) })),
  };
  try {
    const { trackset } = await fetchJSON(appURL(editing.id ? `api/tracksets/${editing.id}` : "api/tracksets"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    closeDialog("trackset-dialog");
    toast(`Saved trackset ${trackset.name}: everyone sees it under Shared tracks`);
    state.selectedShared.clear();
    if ($("#shared-dialog").open) await loadSharedTracks(false);
  } catch (error) {
    $("#trackset-error").textContent = error.message;
    $("#trackset-error").hidden = false;
  }
}

async function deleteTrackset() {
  const editing = state.editingTrackset;
  if (!editing?.id || !window.confirm("Delete this trackset? Its files are not changed; others no longer see the set.")) return;
  try {
    await fetchJSON(appURL(`api/tracksets/${editing.id}`), { method: "DELETE" });
    closeDialog("trackset-dialog");
    toast("Trackset deleted");
    if ($("#shared-dialog").open) await loadSharedTracks(false);
  } catch (error) {
    $("#trackset-error").textContent = error.message;
    $("#trackset-error").hidden = false;
  }
}

// the server files in view (a layered track: its files, colors and the overlay display)
function serverTracksInView() {
  const members = [];
  let layered = false;
  for (const view of trackViews()) {
    const tracks = view.track?.type === "merged" ? (layered = true, view.track.tracks || []) : [view.track];
    for (const track of tracks) {
      const file = serverFileOfTrack(track);
      if (file && !members.some((member) => member.root === file.root && member.path === file.path)) {
        members.push({ ...file, name: track.name, color: typeof track.color === "string" ? track.color : "", format: track.config?.format || "" });
      }
    }
  }
  return { members, layered };
}

function tracksetFromView() {
  const { members, layered } = serverTracksInView();
  if (!members.length) {
    toast("No server files in the view: tracksets group files from the shared server folders", "error");
    return;
  }
  openTracksetEditor(null, members, layered ? "overlay" : null);
}

function serverFileOfTrack(track) {
  const url = track?.config?.url || track?.url;
  if (typeof url !== "string") return null;
  // only this server's /data/ (the same test as localDataURL), not any address with /data/ in it
  const dataPrefix = `${appBaseURL.pathname.replace(/\/$/, "")}/data/`;
  let dataPath;
  if (url.startsWith("/data/")) {
    dataPath = url.slice("/data/".length).split(/[?#]/)[0];
  } else {
    let parsed;
    try { parsed = new URL(url, appBaseURL); } catch { return null; }
    if (parsed.origin !== appBaseURL.origin || !parsed.pathname.startsWith(dataPrefix)) return null;
    dataPath = parsed.pathname.slice(dataPrefix.length);
  }
  const parts = dataPath.split("/").filter(Boolean).map((part) => { try { return decodeURIComponent(part); } catch { return part; } });
  if (/^(home|manual)-[0-9a-f]{18}$|^local$/.test(parts[0] || "")) parts.shift();
  return parts.length > 1 ? { root: parts[0], path: parts.slice(1).join("/") } : null;
}

async function loadRemoteTrack(event) {
  event.preventDefault();
  const url = $("#track-url").value.trim();
  const indexURL = $("#track-index-url").value.trim();
  const name = $("#track-name").value.trim();
  const format = $("#track-format").value.trim();
  if (!url) return;

  const config = { url };
  if (indexURL) config.indexURL = indexURL;
  if (name) config.name = name;
  else {
    try { config.name = decodeURIComponent(new URL(url, location.href).pathname.split("/").pop()); }
    catch { config.name = "Remote track"; }
  }
  if (format) config.format = format;
  setStatus(`Connecting ${config.name}...`, "busy");
  try {
    await loadConfiguredTrack(config);
    closeDialog("url-dialog");
    $("#url-form").reset();
    syncTracks();
    setStatus("Ready");
    toast(`Connected ${config.name}`);
  } catch (error) {
    setStatus("Public track failed to load", "error");
    toast(`Could not load public track: ${error.message}`, "error");
  }
}

const HUB_TRACK_RENDER_LIMIT = 200;
const HUB_REQUEST_TIMEOUT_MS = 45000;

function switchPublicDataTab(tab) {
  state.publicDataTab = tab === "track" ? "track" : "hubs";
  $$('[data-public-tab]').forEach((button) => {
    button.setAttribute("aria-selected", String(button.dataset.publicTab === state.publicDataTab));
  });
  $$('[data-public-panel]').forEach((panel) => {
    panel.hidden = panel.dataset.publicPanel !== state.publicDataTab;
  });
  const trackMode = state.publicDataTab === "track";
  $("#track-url").required = trackMode;
  $("#connect-track-button").hidden = !trackMode;
  ui.loadHubTracks.hidden = trackMode;
  $("#public-data-footer-note").textContent = trackMode
    ? "Supports HTTPS and LAN HTTP data sources"
    : "Choose a catalog entry, then select only the tracks you need";
  if (!trackMode) renderHubCatalog();
}

function openPublicDataDialog() {
  switchPublicDataTab("hubs");
  showDialog("url-dialog");
  refreshPersistentScrollbars();
}

function renderHubCatalog() {
  if (!ui.hubCatalog) return;
  const hubs = hubsForGenome(state.currentGenome, ui.hubCatalogSearch.value);
  ui.hubCatalog.replaceChildren();
  if (!hubs.length) {
    const empty = document.createElement("div");
    empty.className = "hub-catalog-empty";
    empty.textContent = `No catalog hubs match ${state.currentGenome}. You can still inspect a compatible hub URL above.`;
    ui.hubCatalog.append(empty);
    refreshPersistentScrollbars();
    return;
  }

  for (const hub of hubs) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "hub-card";
    button.classList.toggle("selected", state.activeHub?.id === hub.id);

    const sourceRow = document.createElement("div");
    sourceRow.className = "hub-card-source";
    const source = document.createElement("span");
    source.className = hub.source.toLowerCase();
    source.textContent = hub.source;
    const count = document.createElement("small");
    count.textContent = hub.trackCount ? `${hub.trackCount.toLocaleString()} tracks` : hub.kind === "ucsc" ? "UCSC hub.txt" : "JSON data hub";
    sourceRow.append(source, count);

    const name = document.createElement("strong");
    name.textContent = hub.name;
    const description = document.createElement("small");
    description.textContent = hub.description;
    button.append(sourceRow, name, description);
    button.addEventListener("click", () => inspectPublicHub(hub));
    ui.hubCatalog.append(button);
  }
  refreshPersistentScrollbars();
}

function resetHubTrackBrowser() {
  state.hubRequestToken += 1;
  state.hubRequestController?.abort();
  state.hubRequestController = null;
  state.activeHub = null;
  state.publicHubTracks = [];
  state.selectedHubTracks.clear();
  state.selectedHubTrackConfigs.clear();
  state.hubPageOffset = 0;
  state.hubPageTotal = 0;
  ui.hubPrevPage.disabled = true;
  ui.hubNextPage.disabled = true;
  ui.hubTrackBrowser.hidden = true;
  ui.hubTrackEmpty.hidden = false;
  ui.hubTrackEmpty.className = "hub-track-empty";
  ui.hubTrackEmpty.replaceChildren();
  const icon = document.createElement("span");
  icon.setAttribute("aria-hidden", "true");
  icon.textContent = "≋";
  const title = document.createElement("strong");
  title.textContent = "Select a public hub";
  const detail = document.createElement("small");
  detail.textContent = "Its compatible tracks will appear here for search and selection.";
  ui.hubTrackEmpty.append(icon, title, detail);
  updateHubLoadButton();
  renderHubCatalog();
}

function showHubTrackMessage(title, detail, mode = "loading") {
  ui.hubTrackBrowser.hidden = true;
  ui.hubTrackEmpty.hidden = false;
  ui.hubTrackEmpty.className = `hub-track-empty ${mode}`.trim();
  ui.hubTrackEmpty.replaceChildren();
  const icon = document.createElement("span");
  icon.setAttribute("aria-hidden", "true");
  icon.textContent = mode === "error" ? "!" : "G";
  const heading = document.createElement("strong");
  heading.textContent = title;
  const copy = document.createElement("small");
  copy.textContent = detail;
  ui.hubTrackEmpty.append(icon, heading, copy);
}

async function inspectPublicHub(hub, options = {}) {
  const switchingHub = state.activeHub?.id !== hub.id;
  const preserveSelection = options.preserveSelection === true && !switchingHub;
  const offset = Math.max(0, Number(options.offset) || 0);
  const search = switchingHub ? "" : String(options.search ?? ui.hubTrackSearch.value).trim();
  state.hubRequestController?.abort();
  const controller = new AbortController();
  const requestToken = ++state.hubRequestToken;
  state.hubRequestController = controller;
  let timedOut = false;
  const timeout = window.setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, HUB_REQUEST_TIMEOUT_MS);
  state.activeHub = hub;
  state.publicHubTracks = [];
  if (!preserveSelection) {
    state.selectedHubTracks.clear();
    state.selectedHubTrackConfigs.clear();
  }
  updateHubLoadButton();
  renderHubCatalog();
  if (switchingHub) ui.hubTrackSearch.value = "";
  showHubTrackMessage(search ? `Searching ${hub.name}...` : `Reading ${hub.name}...`, "The server is returning one lightweight page of tracks.");
  setStatus(`Reading ${hub.name}...`, "busy");

  try {
    let tracks;
    let skipped = 0;
    const query = new URLSearchParams({
      url: hub.url,
      genome: state.currentGenome,
      kind: hub.kind,
      q: search,
      offset: String(offset),
      limit: String(state.hubPageLimit),
    });
    const result = await fetchJSON(`${appURL("api/public-hub")}?${query}`, { signal: controller.signal });
    if (requestToken !== state.hubRequestToken) return;
    let total;
    let pageOffset;
    if (result.kind === "washu") {
      let normalized;
      ({ tracks: normalized, skipped } = normalizeWashUHub(result.payload, hub));
      normalized = filterHubTracks(normalized, search);
      total = normalized.length;
      pageOffset = Math.min(offset, Math.max(0, total - 1));
      tracks = normalized.slice(pageOffset, pageOffset + state.hubPageLimit);
    } else {
      tracks = Array.isArray(result.tracks) ? result.tracks : [];
      skipped = Number(result.skipped) || 0;
      total = Number(result.total) || 0;
      pageOffset = Number(result.offset) || 0;
    }

    if (!tracks.length && !search) throw new Error(`No supported tracks were found for ${state.currentGenome}`);
    state.publicHubTracks = tracks;
    state.hubPageOffset = pageOffset;
    state.hubPageTotal = total;
    ui.hubTrackEmpty.hidden = true;
    ui.hubTrackBrowser.hidden = false;
    $("#hub-source-label").textContent = `${hub.source} · ${hub.kind === "ucsc" ? "UCSC TRACK HUB" : "JSON DATA HUB"}`;
    $("#hub-name-label").textContent = hub.name;
    const truncated = result.truncated ? " · catalog limit reached" : "";
    $("#hub-track-count-label").textContent = `${total.toLocaleString()} compatible tracks${skipped ? ` · ${skipped.toLocaleString()} non-data entries omitted` : ""}${truncated}`;
    $("#hub-source-link").href = hub.url;
    renderHubTrackRows();
    refreshPersistentScrollbars();
    setStatus("Ready");
  } catch (error) {
    if (requestToken !== state.hubRequestToken || (error.name === "AbortError" && !timedOut)) return;
    state.publicHubTracks = [];
    const message = timedOut ? "The public hub did not respond within 45 seconds" : error.message;
    showHubTrackMessage("Hub could not be read", `${message}. Verify that the source is online and contains ${state.currentGenome}.`, "error");
    setStatus("Public hub failed to load", "error");
    toast(`Could not read public hub: ${message}`, "error");
  } finally {
    window.clearTimeout(timeout);
    if (requestToken === state.hubRequestToken) state.hubRequestController = null;
  }
}

function inspectCustomHub() {
  const value = $("#custom-hub-url").value.trim();
  if (!value) return;
  let url;
  try {
    url = new URL(value).toString();
    if (!/^https?:$/.test(new URL(url).protocol)) throw new Error("Only HTTP and HTTPS URLs are supported");
  } catch (error) {
    toast(`Invalid track hub URL: ${error.message}`, "error");
    return;
  }
  const hub = {
    id: `custom-${url}`,
    source: "Custom",
    kind: inferHubKind(url),
    name: url.split(/[/?#]/).filter(Boolean).at(-1) || "Custom track hub",
    description: "Custom public track hub",
    assemblies: [state.currentGenome],
    url,
  };
  inspectPublicHub(hub);
}

function visibleHubTracks() {
  return [...state.publicHubTracks];
}

function updateHubLoadButton() {
  const count = state.selectedHubTracks.size;
  ui.loadHubTracks.disabled = count === 0;
  ui.loadHubTracks.textContent = count ? `Load ${count.toLocaleString()} selected` : "Load selected tracks";
}

function renderHubTrackRows() {
  const matches = visibleHubTracks();
  const shown = matches.slice(0, HUB_TRACK_RENDER_LIMIT);
  ui.hubTrackList.replaceChildren();
  const start = state.hubPageTotal ? state.hubPageOffset + 1 : 0;
  const end = state.hubPageOffset + shown.length;
  ui.hubTrackStatus.textContent = `Showing ${start.toLocaleString()}–${end.toLocaleString()} of ${state.hubPageTotal.toLocaleString()} · ${state.selectedHubTracks.size.toLocaleString()} selected`;
  ui.hubPrevPage.disabled = state.hubPageOffset <= 0;
  ui.hubNextPage.disabled = end >= state.hubPageTotal;

  if (!shown.length) {
    const empty = document.createElement("div");
    empty.className = "hub-catalog-empty";
    empty.textContent = "No tracks match this filter.";
    ui.hubTrackList.append(empty);
    refreshPersistentScrollbars();
    return;
  }

  for (const track of shown) {
    const row = document.createElement("label");
    row.className = "hub-track-row";
    row.classList.toggle("selected", state.selectedHubTracks.has(track.id));
    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.checked = state.selectedHubTracks.has(track.id);
    checkbox.addEventListener("change", () => {
      if (checkbox.checked) state.selectedHubTracks.add(track.id);
      else state.selectedHubTracks.delete(track.id);
      if (checkbox.checked) state.selectedHubTrackConfigs.set(track.id, track);
      else state.selectedHubTrackConfigs.delete(track.id);
      row.classList.toggle("selected", checkbox.checked);
      updateHubLoadButton();
      ui.hubTrackStatus.textContent = `Showing ${start.toLocaleString()}–${end.toLocaleString()} of ${state.hubPageTotal.toLocaleString()} · ${state.selectedHubTracks.size.toLocaleString()} selected`;
    });

    const copy = document.createElement("span");
    copy.className = "hub-track-copy";
    const name = document.createElement("strong");
    name.textContent = track.name;
    const metadata = document.createElement("small");
    metadata.textContent = [track.sample, track.assay, track.hubGroup].filter(Boolean).join(" · ") || track.url;
    copy.append(name, metadata);
    const format = document.createElement("span");
    format.className = "hub-format-badge";
    format.textContent = track.format || "track";
    row.append(checkbox, copy, format);
    ui.hubTrackList.append(row);
  }
  refreshPersistentScrollbars();
}

function selectShownHubTracks() {
  for (const track of visibleHubTracks().slice(0, HUB_TRACK_RENDER_LIMIT)) {
    state.selectedHubTracks.add(track.id);
    state.selectedHubTrackConfigs.set(track.id, track);
  }
  updateHubLoadButton();
  renderHubTrackRows();
}

function clearSelectedHubTracks() {
  state.selectedHubTracks.clear();
  state.selectedHubTrackConfigs.clear();
  updateHubLoadButton();
  renderHubTrackRows();
}

function searchActiveHubTracks() {
  window.clearTimeout(state.hubSearchTimer);
  state.hubSearchTimer = window.setTimeout(() => {
    if (!state.activeHub) return;
    inspectPublicHub(state.activeHub, {
      offset: 0,
      search: ui.hubTrackSearch.value,
      preserveSelection: true,
    });
  }, 320);
}

function changeHubPage(direction) {
  if (!state.activeHub) return;
  const offset = Math.max(0, state.hubPageOffset + direction * state.hubPageLimit);
  inspectPublicHub(state.activeHub, {
    offset,
    search: ui.hubTrackSearch.value,
    preserveSelection: true,
  });
}

async function loadSelectedHubTracks() {
  const selected = [...state.selectedHubTrackConfigs.values()];
  if (!selected.length) return;
  ui.loadHubTracks.disabled = true;
  setStatus(`Loading ${selected.length} public track${selected.length === 1 ? "" : "s"}...`, "busy");
  let loaded = 0;
  const failures = [];
  for (const track of selected) {
    try {
      await loadConfiguredTrack(track);
      loaded += 1;
    } catch (error) {
      failures.push(`${track.name}: ${error.message}`);
    }
  }
  syncTracks();
  if (loaded) closeDialog("url-dialog");
  if (failures.length) {
    setStatus("Some public tracks failed to load", "error");
    toast(`Loaded ${loaded}; ${failures.length} failed. ${failures[0]}`, "error");
  } else {
    setStatus("Ready");
    toast(`Loaded ${loaded} public track${loaded === 1 ? "" : "s"}`);
  }
  updateHubLoadButton();
}

async function loadCustomReference(event) {
  event.preventDefault();
  const id = $("#reference-id").value.trim();
  const name = $("#reference-name").value.trim() || id;
  const url = $("#reference-url").value.trim();
  const indexURL = $("#reference-index-url").value.trim();
  const cytobandURL = $("#reference-cytoband-url").value.trim();
  if (!id || !url) return;

  const reference = { id, name };
  const normalizedURL = localDataURL(url);
  if (/\.2bit(?:\?|$)/i.test(url)) reference.twoBitURL = normalizedURL;
  else {
    reference.fastaURL = normalizedURL;
    reference.indexURL = localDataURL(indexURL || `${url}.fai`);
  }
  if (cytobandURL) reference.cytobandURL = localDataURL(cytobandURL);

  try {
    await loadGenome(reference, name);
    closeDialog("reference-dialog");
    $("#reference-form").reset();
    toast(`Loaded custom reference ${name}`);
  } catch (error) {
    setStatus("Custom reference failed to load", "error");
    toast(`Could not load custom reference: ${error.message}`, "error");
  }
}

function currentProfileState() {
  if (!state.browser) throw new Error("Genome browser is not ready");
  const session = state.browser.toJSON();
  // AlphaGenome predictions are in-memory tracks: a saved view or a share link cannot bring them back
  const fromAlphaGenome = (track) => track?.genomeCanvasAlphaGenome || (track?.tracks || []).some((t) => t?.genomeCanvasAlphaGenome);
  if (Array.isArray(session.tracks)) session.tracks = session.tracks.filter((track) => !fromAlphaGenome(track));
  session.genomeCanvasHighlights = state.highlights.map(({ id, chr, start, end, color }) => ({ id, chr, start, end, color }));
  session.genomeCanvasCenterGuide = state.centerGuide;
  session.genomeCanvasHighlightColor = normalizeHexColor(ui.highlightColor.value, DEFAULT_HIGHLIGHT_COLOR);
  return session;
}

function profileDocument(name, profileState) {
  const now = new Date().toISOString();
  return {
    schema: "genome-canvas-profile",
    version: 1,
    name,
    createdAt: now,
    updatedAt: now,
    state: profileState,
  };
}

function safeDownloadName(value) {
  return String(value || "genome-canvas-profile")
    .trim()
    .replace(/[^a-z0-9._-]+/gi, "_")
    .replace(/^_+|_+$/g, "")
    .slice(0, 90) || "genome-canvas-profile";
}

function downloadJSON(documentValue, filename) {
  const blob = new Blob([`${JSON.stringify(documentValue, null, 2)}\n`], { type: "application/json;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  anchor.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function profileMetadataText(profile) {
  const updated = profile.updatedAt ? new Date(profile.updatedAt).toLocaleString() : "Unknown date";
  return [
    profile.genome,
    profile.locus,
    `${profile.trackCount || 0} tracks`,
    `${profile.highlightCount || 0} highlights`,
    updated,
  ].filter(Boolean).join(" · ");
}

async function fetchProfile(profileId) {
  return fetchJSON(appURL(`api/profiles/${encodeURIComponent(profileId)}`));
}

async function renderFavoriteProfiles() {
  ui.profileList.innerHTML = '<div class="profile-empty"><b>☆</b><span>Reading saved profiles...</span></div>';
  try {
    const payload = await fetchJSON(appURL("api/profiles"));
    const profiles = Array.isArray(payload.profiles) ? payload.profiles : [];
    renderSharedProfiles(Array.isArray(payload.shared) ? payload.shared : []);
    ui.profileList.replaceChildren();
    if (!profiles.length) {
      const empty = document.createElement("div");
      empty.className = "profile-empty";
      empty.innerHTML = "<b>☆</b><span>No favorite profiles saved yet.</span>";
      ui.profileList.append(empty);
      return;
    }

    for (const profile of profiles) {
      const row = document.createElement("article");
      row.className = "profile-row";
      const copy = document.createElement("div");
      copy.className = "profile-row-copy";
      const name = document.createElement("strong");
      name.textContent = profile.name;
      if (profile.shared) {
        const chip = document.createElement("span");
        chip.className = "profile-shared-chip";
        chip.textContent = "shared";
        name.append(chip);
      }
      const metadata = document.createElement("small");
      metadata.textContent = profileMetadataText(profile);
      copy.append(name, metadata);

      const actions = document.createElement("div");
      actions.className = "profile-row-actions";
      const load = document.createElement("button");
      load.type = "button";
      load.textContent = "Load";
      load.addEventListener("click", () => loadFavoriteProfile(profile));
      const share = document.createElement("button");
      share.type = "button";
      share.className = profile.shared ? "profile-share on" : "profile-share";
      share.textContent = profile.shared ? "Unshare" : "Share";
      share.title = profile.shared ? "Stop sharing it: it is private to this workspace again" : "Share it with the lab: everyone can open it or save a copy; only you change it";
      share.addEventListener("click", async () => {
        try {
          await fetchJSON(appURL(`api/profiles/${encodeURIComponent(profile.id)}/share`), {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ shared: !profile.shared }),
          });
          toast(profile.shared ? `${profile.name} is private again` : `Shared ${profile.name} with the lab`);
          await renderFavoriteProfiles();
        } catch (error) {
          toast(`Could not change sharing: ${error.message}`, "error");
        }
      });
      const download = document.createElement("button");
      download.type = "button";
      download.textContent = "Download";
      download.addEventListener("click", async () => {
        try {
          const record = await fetchProfile(profile.id);
          downloadJSON(record, `${safeDownloadName(profile.name)}.genome-canvas.json`);
        } catch (error) {
          toast(`Could not download profile: ${error.message}`, "error");
        }
      });
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "profile-delete";
      remove.textContent = "Delete";
      remove.addEventListener("click", async () => {
        if (!window.confirm(`Delete favorite profile “${profile.name}”?`)) return;
        try {
          await fetchJSON(appURL(`api/profiles/${encodeURIComponent(profile.id)}`), { method: "DELETE" });
          await renderFavoriteProfiles();
          toast(`Deleted ${profile.name}`);
        } catch (error) {
          toast(`Could not delete profile: ${error.message}`, "error");
        }
      });
      // what the server refuses: its maker, whose workspace this is and administrators stop sharing or delete it
      share.hidden = profile.shared && profile.mayChange === false;
      remove.hidden = profile.mayChange === false;
      actions.append(load, share, download, remove);
      row.append(copy, actions);
      ui.profileList.append(row);
    }
  } catch (error) {
    ui.profileList.innerHTML = `<div class="profile-empty"><b>!</b><span>${escapeHTML(error.message)}</span></div>`;
  }
}

// Favorites other workspaces shared with the lab: open one, or save a copy to your own
function renderSharedProfiles(shared) {
  const list = $("#shared-profile-list");
  $("#shared-profiles-heading").hidden = list.hidden = !shared.length;
  list.replaceChildren();
  for (const profile of shared) {
    const row = document.createElement("article");
    row.className = "profile-row";
    const copy = document.createElement("div");
    copy.className = "profile-row-copy";
    const name = document.createElement("strong");
    name.textContent = profile.name;
    const metadata = document.createElement("small");
    metadata.textContent = `${profile.ownerName || "Someone"} · ${profileMetadataText(profile)}`;
    copy.append(name, metadata);
    const actions = document.createElement("div");
    actions.className = "profile-row-actions";
    const fetchShared = () => fetchJSON(appURL(`api/shared-profiles/${encodeURIComponent(profile.ownerKey)}/${encodeURIComponent(profile.id)}`));
    const load = document.createElement("button");
    load.type = "button";
    load.textContent = "Load";
    load.addEventListener("click", async () => {
      if (!window.confirm(`Replace the current view with “${profile.name}” (${profile.ownerName || "shared"})?`)) return;
      try {
        const record = await fetchShared();
        await applyProfileState(record.state, profile.name);
        closeDialog("profile-dialog");
        toast(`Loaded ${profile.ownerName ? `${profile.ownerName}'s` : "shared"} favorite ${profile.name}`);
      } catch (error) {
        toast(`Could not load profile: ${error.message}`, "error");
      }
    });
    const keep = document.createElement("button");
    keep.type = "button";
    keep.textContent = "Save a copy";
    keep.title = "Add it to your own Favorites (yours to change; theirs is not affected)";
    keep.addEventListener("click", async () => {
      const copyName = window.prompt("Name in your Favorites", profile.name)?.trim();
      if (!copyName) return;
      try {
        const record = await fetchShared();
        await fetchJSON(appURL("api/profiles"), {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name: copyName, state: record.state }),
        });
        toast(`Saved ${copyName} to your Favorites`);
        await renderFavoriteProfiles();
      } catch (error) {
        toast(`Could not save a copy: ${error.message}`, "error");
      }
    });
    actions.append(load, keep);
    row.append(copy, actions);
    list.append(row);
  }
}

// ---------------------------------------------------------------- liftover dialog
// Regions (pasted, or the view) and server files between builds with a chain file on the server (/api/liftover).

async function openLiftover() {
  showDialog("liftover-dialog");
  $("#liftover-error").hidden = true;
  try {
    state.liftover = state.liftover || await fetchJSON(appURL("api/liftover"));
  } catch (error) {
    state.liftover = { available: false, pairs: [], error: error.message };
  }
  const info = state.liftover;
  const view = canonicalBuild(state.currentGenome);
  const sources = [...new Set(info.pairs.map(([from]) => from))];
  ui.liftoverFrom.innerHTML = sources.map((build) => `<option>${escapeHTML(build)}</option>`).join("");
  const into = info.pairs.find(([, to]) => to === view);
  ui.liftoverFrom.value = into ? into[0] : sources[0] || "";
  fillLiftoverTargets(into ? view : null);
  $("#liftover-status").textContent = info.available
    ? `Chains: ${info.pairs.map(([from, to]) => `${from} → ${to}`).join(", ")}. Files: ${info.files ? "converted with CrossMap" : "not available on this server"}.`
    : info.error || "Liftover is not set up on this server (needs liftOver/CrossMap and chain files).";
  for (const id of ["liftover-regions-go", "liftover-file-go"]) $(`#${id}`).disabled = !info.available;
  if (!info.files) $("#liftover-file-go").disabled = true;
  fillLiftoverFiles();
}

function fillLiftoverTargets(preferred) {
  const targets = state.liftover.pairs.filter(([from]) => from === ui.liftoverFrom.value).map(([, to]) => to);
  ui.liftoverTo.innerHTML = targets.map((build) => `<option>${escapeHTML(build)}</option>`).join("");
  if (preferred && targets.includes(preferred)) ui.liftoverTo.value = preferred;
}

function fillLiftoverFiles() {
  const files = [];
  for (const view of trackViews()) {
    const tracks = view.track?.type === "merged" ? view.track.tracks || [] : [view.track];
    for (const track of tracks) {
      const file = serverFileOfTrack(track);
      if (file && !files.some((item) => item.root === file.root && item.path === file.path)) files.push({ ...file, name: track.name });
    }
  }
  ui.liftoverFile.innerHTML = files.length
    ? files.map((file, index) => `<option value="${index}">${escapeHTML(file.name)} — /${escapeHTML(file.path)}</option>`).join("")
    : "<option value=\"\">No server tracks in the view</option>";
  ui.liftoverFile.files = files;
}

function switchLiftoverTab(tab) {
  $$("[data-liftover-tab]").forEach((button) => {
    button.classList.toggle("active", button.dataset.liftoverTab === tab);
    button.setAttribute("aria-selected", String(button.dataset.liftoverTab === tab));
  });
  $$("[data-liftover-panel]").forEach((panel) => { panel.hidden = panel.dataset.liftoverPanel !== tab; });
}

async function liftoverRegions() {
  const button = $("#liftover-regions-go");
  button.disabled = true;
  $("#liftover-error").hidden = true;
  try {
    const result = await fetchJSON(appURL("api/liftover/regions"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ from: ui.liftoverFrom.value, to: ui.liftoverTo.value, text: $("#liftover-regions").value }),
    });
    renderLiftoverResults(result);
  } catch (error) {
    $("#liftover-error").textContent = error.message;
    $("#liftover-error").hidden = false;
  } finally {
    button.disabled = false;
  }
}

function renderLiftoverResults(result) {
  const box = $("#liftover-results"), here = canonicalBuild(state.currentGenome) === result.to;
  box.replaceChildren();
  if (!result.regions.length) {
    box.innerHTML = '<p class="build-note">Nothing to convert: paste regions above.</p>';
    return;
  }
  const table = document.createElement("table");
  table.className = "liftover-table";
  table.innerHTML = `<thead><tr><th>${escapeHTML(result.from)}</th><th>${escapeHTML(result.to)}</th></tr></thead>`;
  const body = document.createElement("tbody");
  const lines = [];
  for (const row of result.regions) {
    const line = document.createElement("tr");
    const input = document.createElement("td");
    input.textContent = row.input;
    const output = document.createElement("td");
    if (row.mapped?.length) {
      row.mapped.forEach((hit, index) => {
        lines.push(`${hit.chrom}\t${hit.start}\t${hit.end}${row.name ? `\t${row.name}` : ""}`);
        if (index) output.append(document.createElement("br"));
        if (here) {
          const go = document.createElement("button");
          go.type = "button";
          go.className = "liftover-locus";
          go.textContent = hit.locus;
          go.title = "Go there";
          go.addEventListener("click", () => { closeDialog("liftover-dialog"); state.browser.search(hit.locus); });
          output.append(go);
        } else {
          const text = document.createElement("span");
          text.className = "liftover-locus";
          text.textContent = hit.locus;
          output.append(text);
        }
      });
      if (row.mapped.length > 1) output.title = "Split: parts map to several places";
    } else {
      output.className = "liftover-miss";
      output.textContent = row.error || "Not mapped";
    }
    line.append(input, output);
    body.append(line);
  }
  table.append(body);
  const copy = document.createElement("button");
  copy.type = "button";
  copy.className = "secondary-button small";
  copy.textContent = `Copy ${lines.length} ${result.to} region${lines.length === 1 ? "" : "s"} (BED)`;
  copy.disabled = !lines.length;
  copy.addEventListener("click", () => navigator.clipboard?.writeText(lines.join("\n") + "\n").then(() => toast("Copied")).catch(() => window.prompt("Copy:", lines.join("\n"))));
  box.append(table, copy);
}

async function liftoverFile() {
  const file = ui.liftoverFile.files?.[Number(ui.liftoverFile.value)];
  if (!file) {
    toast("Load the server file first, then pick it here", "error");
    return;
  }
  const from = ui.liftoverFrom.value, to = ui.liftoverTo.value;
  const item = document.createElement("li");
  item.innerHTML = `<b>${escapeHTML(file.name)}</b> <span>${escapeHTML(from)} → ${escapeHTML(to)}</span><small>Starting…</small>`;
  $("#liftover-jobs").prepend(item);
  const status = item.querySelector("small");
  try {
    const job = await runLiftover({ ...file, from, to }, (update) => { status.textContent = update.message; });
    status.textContent = `${job.message} · /${job.file.path}`;
    setStatus("Ready");
    const load = document.createElement("button");
    load.type = "button";
    load.className = "secondary-button small";
    load.textContent = canonicalBuild(state.currentGenome) === to ? "Load it" : `Load (view is ${state.currentGenome})`;
    load.addEventListener("click", async () => {
      try {
        const payload = await fetchTrackPayload(job.file.root, job.file.path);
        await loadConfiguredTrack(payload.track);
        syncTracks();
        toast(`Loaded ${payload.track.name}`);
      } catch (error) {
        toast(error.message, "error");
      }
    });
    item.append(load);
  } catch (error) {
    item.classList.add("failed");
    status.textContent = error.message;
    setStatus("Liftover failed", "error");
  }
}

async function openFavoriteProfiles() {
  if (!ui.profileName.value) ui.profileName.value = `${state.currentGenome} favorite`;
  showDialog("profile-dialog");
  await renderFavoriteProfiles();
}

async function saveFavoriteProfile() {
  const name = ui.profileName.value.trim();
  if (!name) {
    ui.profileName.focus();
    toast("Enter a profile name", "error");
    return;
  }
  setStatus(`Saving favorite ${name}...`, "busy");
  try {
    await fetchJSON(appURL("api/profiles"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, state: currentProfileState() }),
    });
    await renderFavoriteProfiles();
    setStatus("Favorite profile saved");
    toast(`Saved favorite ${name}`);
  } catch (error) {
    setStatus("Favorite profile could not be saved", "error");
    toast(`Could not save profile: ${error.message}`, "error");
  }
}

async function applyProfileState(profileState, profileName = "Favorite profile") {
  const browserConfig = normalizeBrowserConfigURLs(JSON.parse(JSON.stringify(profileState)));
  const restoredHighlights = normalizeHighlights(browserConfig.genomeCanvasHighlights);
  const restoredCenterGuide = browserConfig.genomeCanvasCenterGuide === true;
  const restoredHighlightColor = normalizeHexColor(browserConfig.genomeCanvasHighlightColor, DEFAULT_HIGHLIGHT_COLOR);
  delete browserConfig.genomeCanvasHighlights;
  delete browserConfig.genomeCanvasCenterGuide;
  delete browserConfig.genomeCanvasHighlightColor;
  const deferredTracks = (browserConfig.tracks || []).filter(requiresCustomRenderer);
  if (deferredTracks.length) browserConfig.tracks = browserConfig.tracks.filter((track) => !requiresCustomRenderer(track));
  Object.assign(browserConfig, {
    showNavigation: false,
    showIdeogram: true,
    showRuler: true,
    showSVGButton: false,
    showCenterGuideButton: false,
    showCenterGuide: false,
    showCursorTrackGuide: true,
    showTrackLabels: true,
    showSampleNames: true,
    showGearColumn: false,
    queryParametersSupported: false,
  });

  setStatus(`Loading ${profileName}...`, "busy");
  await state.browser.loadSessionObject(browserConfig);
  installTrackReorderUI();
  await state.browser.layoutChange?.();
  for (const trackConfig of deferredTracks) await loadConfiguredTrack(trackConfig);
  state.highlights = restoredHighlights;
  state.highlightDraft = null;
  state.centerGuide = restoredCenterGuide;
  state.browser.doShowCenterLine = restoredCenterGuide;
  state.browser.setCenterLineVisibility?.(restoredCenterGuide);
  $("#center-guide-button").setAttribute("aria-pressed", String(restoredCenterGuide));
  ui.highlightColor.value = restoredHighlightColor;
  $(".highlight-color span").style.background = restoredHighlightColor;
  setCurrentGenome(state.browser.genome?.id || browserConfig.genome || browserConfig.reference?.id || state.currentGenome);
  applyLoadedTrackStyles();
  updateLocus();
  syncTracks();
  scheduleHighlightRender();
  setStatus(`${profileName} loaded`);
}

async function loadFavoriteProfile(profile) {
  if (!window.confirm(`Replace the current view with “${profile.name}”?`)) return;
  try {
    const record = await fetchProfile(profile.id);
    await applyProfileState(record.state, profile.name);
    closeDialog("profile-dialog");
    toast(`Loaded favorite ${profile.name}`);
  } catch (error) {
    setStatus("Favorite profile failed to load", "error");
    toast(`Could not load profile: ${error.message}`, "error");
  }
}

function downloadCurrentProfile() {
  const name = ui.profileName.value.trim() || `${state.currentGenome} favorite`;
  downloadJSON(profileDocument(name, currentProfileState()), `${safeDownloadName(name)}.genome-canvas.json`);
  toast("Current profile downloaded");
}

async function importFavoriteProfile(file) {
  if (!file) return;
  try {
    const parsed = JSON.parse(await file.text());
    const importedState = parsed?.schema === "genome-canvas-profile" ? parsed.state : (parsed.state || parsed);
    if (!importedState || !Array.isArray(importedState.tracks)) throw new Error("File is not a Genome Canvas or IGV session profile");
    const fallbackName = file.name.replace(/(?:\.genome-canvas)?\.json$/i, "") || "Imported profile";
    const name = ui.profileName.value.trim() || parsed.name || fallbackName;
    await fetchJSON(appURL("api/profiles"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, state: importedState }),
    });
    ui.profileName.value = name;
    await renderFavoriteProfiles();
    toast(`Imported favorite ${name}`);
  } catch (error) {
    toast(`Could not import profile: ${error.message}`, "error");
  } finally {
    $("#import-profile-file").value = "";
  }
}

async function shareCurrentView() {
  if (!state.browser) return;
  setStatus("Saving shared view...", "busy");
  try {
    const session = currentProfileState();
    const payload = await fetchJSON(appURL("api/sessions"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(session),
    });
    const url = new URL(window.location.origin + window.location.pathname);
    url.searchParams.set("session", payload.id);
    ui.shareUrl.value = url.toString();
    $("#share-created-label").textContent = `View ${payload.id}`;
    if (desktopMode) postDesktopMessage({ type: "share", url: url.toString(), id: payload.id });
    else showDialog("share-dialog");
    setStatus("Shared view saved");
  } catch (error) {
    setStatus("Shared view could not be saved", "error");
    toast(`Could not create share link: ${error.message}`, "error");
  }
}

async function copyShareLink() {
  try {
    await navigator.clipboard.writeText(ui.shareUrl.value);
    toast("Share link copied");
    $("#copy-share-button").textContent = "Copied";
    window.setTimeout(() => { $("#copy-share-button").textContent = "Copy"; }, 1500);
  } catch {
    ui.shareUrl.select();
    document.execCommand("copy");
    toast("Share link copied");
  }
}

// Reads the root <svg> size without parsing the whole document, which can be
// several megabytes for dense views.
function svgRootSize(svgText) {
  const root = svgText.slice(0, svgText.indexOf(">", svgText.indexOf("<svg")) + 1);
  const attribute = (name) => Number.parseFloat((root.match(new RegExp(`\\s${name}="([\\d.]+)`)) || [])[1]);
  const viewBox = ((root.match(/\sviewBox="([^"]+)"/) || [])[1] || "").split(/[\s,]+/).map(Number);
  return {
    width: attribute("width") || viewBox[2] || ui.viewer.clientWidth,
    height: attribute("height") || viewBox[3] || ui.viewer.scrollHeight,
  };
}

let exportInProgress = false;

// PNG exports have a transparent background: the SVG's backdrop and the full-width white rectangles IGV
// clears each track with become fill="none". Small white boxes (label halos, the track-name box) stay, so
// names remain readable where they cross features.
function transparentBackground(svgText, width) {
  const white = /fill="(?:white|#fff|#ffffff|rgb\(\s*255,\s*255,\s*255\s*\))"/i;
  return svgText.replace(/<rect\b[^>]*>/g, (tag) => {
    if (!white.test(tag)) return tag;
    const w = tag.match(/\bwidth="([\d.]+)(%?)"/);
    const full = /id="svg_output_backdrop"/.test(tag) || (w && (w[2] === "%" || Number(w[1]) >= width * 0.5));
    return full ? tag.replace(white, 'fill="none"') : tag;
  });
}

/** Exported figures are set in Arial: IGV's own labels mix Arial, sans-serif, Verdana and monospace. */
function arialFonts(svgText) {
  return svgText
    .replace(/font-family="[^"]*"/g, 'font-family="Arial"')
    .replace(/font-family:\s*[^;"]+/g, "font-family: Arial")
    .replace(/(\bfont(?:=|:\s*)"?[^";]*?\d+(?:\.\d+)?px\s+)[^";]+/g, "$1Arial");
}

const FORMAT_NAMES = { png: "PNG", svg: "SVG", pdf: "PDF" };

/** Exports the canvas as PNG (transparent), SVG or vector PDF: the same SVG rendering of the view in each format. */
async function exportView(format = "png") {
  if (!state.browser || exportInProgress) return;
  if (!FORMAT_NAMES[format]) format = "png";
  const name = FORMAT_NAMES[format];
  exportInProgress = true;
  const exportButtons = [...document.querySelectorAll("#export-controls button")];
  for (const button of exportButtons) button.disabled = true;
  setStatus(`Generating ${name}...`, "busy");
  // Let the status and disabled button paint before the synchronous SVG render.
  await new Promise((resolve) => window.requestAnimationFrame(() => window.setTimeout(resolve, 0)));
  try {
    // Exported figures always use the light (publication) canvas palette on a
    // transparent background. The export renders into its own SVG context, so
    // the screen needs no repaint.
    let svgText;
    const screenPalette = canvasTheme();
    setCanvasTheme(LIGHT_CANVAS);
    try {
      svgText = await state.browser.toSVG();
    } finally {
      setCanvasTheme(screenPalette);
    }
    const { width } = svgRootSize(svgText);
    svgText = arialFonts(transparentBackground(svgText, width));
    const loci = String(state.browser.currentLoci());
    const blob = await figureBlob(svgText, format, { scale: 2, max: 8192, title: `Genome Canvas ${loci}` });
    const locus = loci.replace(/[^a-z0-9_-]+/gi, "_").slice(0, 80);
    saveBlob(blob, `genome-canvas_${state.currentGenome}_${locus}.${format}`);
    setStatus(`${name} exported`);
    toast(`${name} exported`);
  } catch (error) {
    setStatus(`${name} export failed`, "error");
    toast(`Could not export ${name}: ${error.message}`, "error");
  } finally {
    exportInProgress = false;
    for (const button of exportButtons) button.disabled = false;
  }
}

async function searchLocation(queryValue) {
  const query = String(queryValue || "").trim();
  if (!query || !state.browser) return;
  setStatus(`Searching for ${query}...`, "busy");
  try {
    if (/^rs\d+$/i.test(query)) {
      const parameters = new URLSearchParams({ q: query, genome: state.currentGenome });
      const variant = await fetchJSON(`${appURL("api/variant-search")}?${parameters}`);
      await state.browser.search(variant.locus);
      ui.locus.value = variant.rsid;
      toast(`${variant.rsid} · ${variant.chromosome}:${variant.position.toLocaleString()} · ${variant.source}`);
    } else {
      await state.browser.search(query);
    }
    setStatus("Ready");
  } catch (error) {
    setStatus("Location not found", "error");
    toast(`Could not locate "${query}": ${error.message}`, "error");
  }
}

// Tracks named in a link (e.g. enhancer-gene loops from the Perturb viewer); one already open is not added again.
async function loadLinkedTracks(tracks) {
  const open = new Set(trackViews().map((view) => view.track?.url || view.track?.config?.url).filter(Boolean));
  let failed = 0;
  for (const config of tracks) {
    if (open.has(config.url)) continue;
    try {
      await loadConfiguredTrack(config);
    } catch (error) {
      failed += 1;
      toast(`Could not load ${config.name}: ${error.message}`, "error");
    }
  }
  if (tracks.length) syncTracks();
  return failed;
}

// A genomecanvas:// link (or ?locus= query) arriving while the browser is open: jump there in place, keeping the tracks.
async function openLinkedLocation(search) {
  const link = linkedView(search);
  if (link.genome && link.genome !== state.currentGenome && [...ui.genome.options].some((option) => option.value === link.genome)) {
    await selectDesktopGenome(link.genome);
  }
  await loadLinkedTracks(link.tracks);
  if (link.locus) await searchLocation(link.locus);
  if (link.highlights.length) {
    const stamp = Date.now();
    state.highlights.push(...link.highlights.map((highlight, index) => ({ ...highlight, id: `link-highlight-${stamp}-${index}` })));
    scheduleHighlightRender();
    notifyDesktopHost();
  }
}

async function selectDesktopGenome(genome) {
  if (!state.browser || !genome || genome === state.currentGenome) return;
  const option = [...ui.genome.options].find((item) => item.value === genome);
  try {
    await loadGenome(genome, option?.textContent || genome);
  } catch (error) {
    setStatus("Reference genome failed to load", "error");
    toast(`Could not load reference genome: ${error.message}`, "error");
  }
}

function selectDesktopWorkspace(workspaceId) {
  const workspace = state.workspaceCatalog.find((item) => item.id === workspaceId);
  if (workspace && workspace.id !== state.workspace?.id) enterWorkspace(workspace);
}

async function createDesktopWorkspace(nameValue) {
  const name = String(nameValue || "").trim();
  if (!name) return false;
  setStatus(`Creating project ${name}...`, "busy");
  try {
    const { workspace } = await fetchJSON(appURL("api/workspaces"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }),
    });
    announceWorkspace(workspace);
    window.location.reload();
    return true;
  } catch (error) {
    setStatus("Project could not be created", "error");
    toast(`Could not create project: ${error.message}`, "error");
    return false;
  }
}

async function deleteDesktopWorkspace(workspaceId) {
  const workspace = state.workspaceCatalog.find((item) => item.id === workspaceId);
  if (!workspace || workspace.kind !== "manual") return false;
  setStatus(`Deleting project ${workspace.name}...`, "busy");
  try {
    await fetchJSON(appURL(`api/workspaces/${encodeURIComponent(workspace.id)}`), { method: "DELETE" });
    if (state.workspace?.id === workspace.id) {
      state.workspace = null;
      announceWorkspace(null);
      window.location.reload();
    } else {
      await loadWorkspaceCatalog();
      setStatus("Project deleted");
    }
    return true;
  } catch (error) {
    setStatus("Project could not be deleted", "error");
    toast(`Could not delete project: ${error.message}`, "error");
    return false;
  }
}

function removeDesktopTrack(index) {
  const view = desktopTrackViews()[Number(index)];
  if (!view?.track || !state.browser) return false;
  state.browser.removeTrack(view.track);
  syncTracks();
  return true;
}

function moveDesktopTrack(fromIndex, toIndex) {
  if (!state.browser) return false;
  const views = desktopTrackViews();
  const from = Number(fromIndex);
  const to = Math.max(0, Math.min(views.length - 1, Number(toIndex)));
  if (!Number.isInteger(from) || !Number.isInteger(to) || from < 0 || from >= views.length || from === to) return false;
  const tracks = views.map((view) => view.track);
  const [moved] = tracks.splice(from, 1);
  tracks.splice(to, 0, moved);
  tracks.forEach((track, index) => { track.order = (index + 1) * 10; });
  state.browser.reorderTracks?.();
  state.browser.layoutChange?.();
  syncTracks();
  return true;
}

function setDesktopHighlightColor(colorValue) {
  const color = normalizeHexColor(colorValue, DEFAULT_HIGHLIGHT_COLOR);
  ui.highlightColor.value = color;
  $(".highlight-color span").style.background = color;
  if (state.highlightDraft) {
    state.highlightDraft.color = color;
    scheduleHighlightRender();
  }
  notifyDesktopHost();
}

// ---------------------------------------------------------------- LocusCompare
// A GWAS track in view against the eQTLs of one gene (GTEx) in one region: /api/locuscompare matches the variants,
// picks the lead SNP and computes LD; locuscompare.mjs draws the figure. Opened from a GWAS track's menu or a SNP's
// popup (with that SNP as the lead) and from the sidebar. One plot is computed at a time.

function gwasTrackViews() {
  return trackViews().filter((view) => {
    const track = view.track;
    return (track?.type === "gwas" || String(track?.config?.format || "").toLowerCase() === "gwas") && serverFileOfTrack(track);
  });
}

function locusCompareRegion(lead) {
  const frame = state.browser?.referenceFrameList?.[0];
  if (!frame) return "";
  const chrom = frame.chr;
  let start = Math.max(1, Math.round(frame.start) + 1);
  let end = Math.round(frame.end);
  const max = state.locusCompare?.maxRegion || 3_000_000;
  if (lead?.position) {  // a SNP's popup: 1 Mb around it, unless the view is smaller
    if (end - start > 1_000_000 || lead.position < start || lead.position > end) { start = Math.max(1, lead.position - 500_000); end = lead.position + 500_000; }
  } else if (end - start > max) {
    const mid = Math.round((start + end) / 2);
    start = Math.max(1, mid - 500_000);
    end = mid + 500_000;
  }
  return `${chrom}:${start.toLocaleString()}-${end.toLocaleString()}`;
}

async function openLocusCompare(track = null, lead = null) {
  showDialog("locuscompare-dialog");
  $("#lc-error").hidden = true;
  const views = gwasTrackViews();
  const select = $("#lc-gwas");
  select.innerHTML = views.length
    ? views.map((view, index) => `<option value="${index}">${escapeHTML(view.track.name)}</option>`).join("")
    : '<option value="">No GWAS track from the server in view</option>';
  select.views = views;
  const at = track ? views.findIndex((view) => view.track === track) : 0;
  select.value = String(Math.max(0, at));
  $("#lc-region").value = locusCompareRegion(lead);
  $("#lc-lead").value = lead?.id || "";
  // the gene list is the last plot's region's; a gene picked there is not carried to another region
  const plotted = state.locusCompareData?.region;
  let opened = null;
  try { opened = parseLocusCompareRegion($("#lc-region").value); } catch { /* reported when plotting */ }
  if (!plotted || !opened || plotted.chrom !== opened.chrom || plotted.start !== opened.start || plotted.end !== opened.end) {
    $("#lc-gene").value = "";
  }
  try {
    state.locusCompare = state.locusCompare || await fetchJSON(appURL("api/locuscompare/sources"));
  } catch (error) {
    state.locusCompare = { available: false, sources: [], ld: { available: false, populations: [] }, error: error.message };
  }
  const info = state.locusCompare;
  const sourceSelect = $("#lc-source");
  const previous = sourceSelect.value;
  sourceSelect.innerHTML = info.sources.map((source) => `<option value="${escapeHTML(source.id)}">${escapeHTML(source.label)}</option>`).join("");
  if (info.sources.some((source) => source.id === previous)) sourceSelect.value = previous;
  fillLocusCompareTissues();
  const ld = $("#lc-ld");
  const ldWas = ld.value;
  ld.innerHTML = info.ld.populations.map((pop) => `<option value="${escapeHTML(pop)}">1000 Genomes ${escapeHTML(pop)}</option>`).join("")
    + '<option value="study">The study\'s own LD (when the file has it)</option>';
  ld.value = ldWas || (info.ld.populations.includes("EUR") ? "EUR" : "study");
  $("#lc-subset-field").hidden = true;
  $("#lc-go").disabled = !info.available || !views.length;
  if (!info.available) {
    showLocusCompareError(info.error || "LocusCompare is not set up on this server (eQTL files, see genome-canvas/README.md).");
  } else if (!views.length) {
    showLocusCompareError("Load a GWAS track (.gwas.gz with a Tabix index) from the server first, e.g. from Shared tracks.");
  } else {
    void runLocusCompare();
  }
}

function fillLocusCompareTissues() {
  const source = state.locusCompare?.sources.find((item) => item.id === $("#lc-source").value) || state.locusCompare?.sources[0];
  const tissue = $("#lc-tissue");
  const was = tissue.value;
  tissue.innerHTML = (source?.tissues || []).map((item) => `<option value="${escapeHTML(item.key)}">${escapeHTML(item.label)}${item.local ? "" : " · remote"}</option>`).join("");
  const keys = (source?.tissues || []).map((item) => item.key);
  tissue.value = keys.includes(was) ? was : keys.includes(state.locusCompare?.defaultTissue) ? state.locusCompare.defaultTissue : keys[0] || "";
}

function showLocusCompareError(message) {
  $("#lc-error").textContent = message;
  $("#lc-error").hidden = !message;
}

function parseLocusCompareRegion(text) {
  const match = String(text || "").replace(/[,\s]/g, "").match(/^(chr)?([0-9XYMT]+):(\d+)-(\d+)$/i);
  if (!match) throw new Error("Region: chr:start-end, e.g. chr6:12,400,000-13,400,000");
  return { chrom: `chr${match[2].toUpperCase()}`, start: Number(match[3]), end: Number(match[4]) };
}

async function runLocusCompare(changes = {}) {
  if (state.locusCompareBusy) return;  // one plot at a time
  const views = $("#lc-gwas").views || [];
  const view = views[Number($("#lc-gwas").value)];
  if (!view) return;
  let region;
  try { region = parseLocusCompareRegion($("#lc-region").value); } catch (error) { showLocusCompareError(error.message); return; }
  const url = new URL(appURL("api/locuscompare"), location.href);
  const parameters = {
    track: view.track.config?.url || view.track.url, label: String(view.track.name || "GWAS").replace(/(\.(hg19|hg38|grch37|grch38))?(\.ld)?\.gwas(\.(gz|bgz))?$/i, ""),
    chrom: region.chrom, start: region.start, end: region.end,
    source: $("#lc-source").value, tissue: $("#lc-tissue").value, gene: $("#lc-gene").value, ld: $("#lc-ld").value,
    lead: $("#lc-lead").value.trim(), subset: $("#lc-subset-field").hidden ? "" : $("#lc-subset").value, ...changes,
  };
  for (const [name, value] of Object.entries(parameters)) if (value !== "" && value != null) url.searchParams.set(name, value);
  state.locusCompareBusy = true;
  $("#lc-go").disabled = true;
  lockLocusCompareControls(true);
  $("#lc-figure").classList.add("busy");
  showLocusCompareError("");
  const remote = !(state.locusCompare?.sources.find((s) => s.id === parameters.source)?.tissues.find((t) => t.key === parameters.tissue)?.local ?? true);
  $("#lc-status").textContent = remote ? "Reading the eQTLs from the eQTL Catalogue (remote, a few seconds)…" : "Matching variants and computing LD…";
  try {
    const data = await fetchJSON(url.toString());
    state.locusCompareData = data;
    renderLocusCompare(data);
  } catch (error) {
    showLocusCompareError(error.message);
    $("#lc-status").textContent = "";
    // a lead the server cannot find here is not tried again with the next region
    if (/is not among the variants/i.test(error.message)) $("#lc-lead").value = "";
  } finally {
    state.locusCompareBusy = false;
    $("#lc-go").disabled = false;
    lockLocusCompareControls(false);
    $("#lc-figure").classList.remove("busy");
  }
}

// The controls that start a plot are locked while one is computed (one at a time), so they show what it uses
function lockLocusCompareControls(busy) {
  for (const id of ["lc-gwas", "lc-source", "lc-tissue", "lc-gene", "lc-ld", "lc-subset"]) $(`#${id}`).disabled = busy;
  for (const id of ["lc-region", "lc-lead"]) $(`#${id}`).readOnly = busy;
}

function renderLocusCompare(data) {
  // the gene list follows the region and tissue; the chosen gene is shown even when picked automatically
  const gene = $("#lc-gene");
  const wanted = gene.value;
  gene.innerHTML = '<option value="">Best match</option>' + data.egenes.map((item) => `<option value="${escapeHTML(item.id)}">${escapeHTML(item.symbol)} · min P ${item.minP.toExponential(1)}</option>`).join("");
  gene.value = data.egenes.some((item) => item.id === wanted) ? wanted : "";
  const subsetField = $("#lc-subset-field");
  subsetField.hidden = !data.gwas.subsets.length;
  if (data.gwas.subsets.length) {
    $("#lc-subset").innerHTML = data.gwas.subsets.map((item) => `<option>${escapeHTML(item)}</option>`).join("");
    $("#lc-subset").value = data.gwas.subset;
  }
  const accent = getComputedStyle(document.documentElement).getPropertyValue("--accent").trim() || "#4c7a86";
  const figure = locusCompareSVG(data, { theme: canvasTheme(), accent });
  $("#lc-figure").innerHTML = figure.svg;
  state.locusCompareFigure = figure;
  const lead = data.snps.find((item) => item.id === data.lead);
  $("#lc-lead").value = "";
  $("#lc-lead").placeholder = lead ? `${lead.rsid || lead.id} (automatic)` : "automatic";
  if (data.ld.source === "study" || !data.gwas.studyLD) $("#lc-ld").querySelector('option[value="study"]').disabled = !data.gwas.studyLD;
  $("#lc-status").textContent = `${data.eqtl.symbol} in ${data.eqtl.tissueLabel}: ${data.snps.length.toLocaleString()} shared variants · lead ${lead?.rsid || lead?.id || "—"}`
    + `${data.ld.available ? ` · ${data.ld.label}` : ` · LD: ${data.ld.reason}`}${data.eqtl.significantOnly ? " · eQTLs: significant pairs only" : ""} · click a point to use it as the lead`;
  for (const id of ["lc-goto", "lc-svg", "lc-png", "lc-pdf", "lc-tsv"]) $(`#${id}`).disabled = false;
}

function locusCompareHit(event) {
  const figure = state.locusCompareFigure;
  const svg = $("#lc-figure svg");
  if (!figure || !svg) return null;
  const box = svg.getBoundingClientRect();
  const x = (event.clientX - box.left) * (figure.width / box.width);
  const y = (event.clientY - box.top) * (figure.height / box.height);
  let best = null;
  let distance = Infinity;
  for (const point of figure.points) {
    const d = Math.hypot(point.x - x, point.y - y);
    if (d <= point.r && d < distance) { best = point; distance = d; }
  }
  return best ? state.locusCompareData.snps[best.i] : null;
}

function locusCompareFile(extension) {
  const data = state.locusCompareData;
  const name = `locuscompare_${data.gwas.label}_${data.eqtl.symbol}_${data.eqtl.tissue}_${data.region.chrom}_${data.region.start}-${data.region.end}`;
  return `${name.replace(/[^a-z0-9_.-]+/gi, "_").slice(0, 140)}.${extension}`;
}

function downloadLocusCompare(blob, name) {
  const href = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = href;
  anchor.download = name;
  anchor.click();
  window.setTimeout(() => URL.revokeObjectURL(href), 1000);
}

async function exportLocusCompare(kind) {
  const data = state.locusCompareData;
  if (!data) return;
  if (kind === "tsv") {
    downloadLocusCompare(new Blob([locusCompareTSV(data)], { type: "text/tab-separated-values" }), locusCompareFile("tsv"));
    return;
  }
  // exported figures use the light palette on a transparent background, as the PNG export of the view
  const figure = locusCompareSVG(data, { theme: LIGHT_CANVAS, accent: "#4c7a86" });
  try {
    downloadLocusCompare(await figureBlob(figure.svg, kind, { scale: 2, title: "LocusCompare" }), locusCompareFile(kind));
  } catch (error) {
    toast(`Could not export ${kind.toUpperCase()}: ${error.message}`, "error");
  }
}

// ---------------------------------------------------------------- GREAT
// The GREAT module (../great/, at the gateway's /great/): enrichment of GO terms and phenotypes near a region set.
// Opened from a region track's menu (that track as the test regions) or the rail button, when this server has it
// (greatAvailable); the Mac app opens it in the default browser.

/** The URL of a track GREAT can read (BED-like text on the server or a public address), else null. */
function greatRegionURL(track) {
  const url = track?.config?.url || track?.url;
  if (typeof url !== "string" || !/^(https?:|\/|data\/)/i.test(url)) return null;
  let path;
  try { path = new URL(url, location.href).pathname; } catch { return null; }
  return /\.(bed|narrowpeak|broadpeak|bedgraph|csv|tsv|txt|xls)(\.b?gz)?$/i.test(path) ? new URL(url, location.href).toString() : null;
}

const GREAT_URL = new URL("/great/", location.origin);
let greatAvailable = false;

async function detectGREAT() {
  // GREAT sits beside Genome Canvas behind the gateway; not in This Mac mode or a stand-alone Genome Canvas
  if (!location.pathname.startsWith("/genome-canvas/")) return;
  try {
    greatAvailable = (await fetch(new URL("api/health", GREAT_URL))).ok;
  } catch { greatAvailable = false; }
  $("#great-button").hidden = !greatAvailable;
}

function openGREAT(track = null) {
  const url = new URL(GREAT_URL);
  const regions = greatRegionURL(track);
  if (regions) {
    url.searchParams.set("track", regions);
    url.searchParams.set("name", track.name || "");
  }
  if (state.currentGenome) url.searchParams.set("genome", state.currentGenome);
  if (desktopMode) postDesktopMessage({ type: "openURL", url: url.toString() });
  else window.open(url.toString(), "_blank", "noopener");
}

/** "LocusCompare…" in a GWAS track's menu, and a link in its SNP popups (that SNP as the lead). */
function installLocusCompareMenus() {
  const utils = state.browser?.menuUtils;
  if (utils && !utils.__genomeCanvasLocusCompare) {
    const original = utils.trackMenuItemList.bind(utils);
    utils.trackMenuItemList = function trackMenuItemList(trackView) {
      const items = original(trackView);
      const track = trackView?.track;
      const gwas = track?.type === "gwas" || String(track?.config?.format || "").toLowerCase() === "gwas";
      if (gwas && serverFileOfTrack(track)) {
        items.unshift({ label: "LocusCompare with GTEx eQTLs…", click() { void openLocusCompare(track); } }, "<hr/>");
      }
      if (greatAvailable && greatRegionURL(track)) {
        items.unshift({ label: "GREAT enrichment of these regions…", click() { openGREAT(track); } }, "<hr/>");
      }
      return items;
    };
    utils.__genomeCanvasLocusCompare = true;
  }
  state.browser.on("trackclick", (track, popupData) => {
    const gwas = track?.type === "gwas" || String(track?.config?.format || "").toLowerCase() === "gwas";
    if (!gwas || !Array.isArray(popupData) || !serverFileOfTrack(track)) return undefined;
    const field = (names) => popupData.find((row) => names.includes(String(row?.name || "").toLowerCase().replace(/:$/, "")))?.value;
    const rsid = String(field(["rsid", "snp", "id", "name"]) || "");
    const position = Number(String(field(["position", "pos", "bp", "location"]) || "").replace(/[^0-9]/g, "")) || null;
    state.locusCompareClick = { track, id: /^rs\d+$/i.test(rsid) ? rsid : "", position };
    // IGV puts a {name, value} row's value into a title attribute too, which the link's quotes would break;
    // an {html} row is inserted as it is (the same markup as IGV's own rows)
    popupData.push({ html: '<div><span>LocusCompare</span>&nbsp&nbsp&nbsp<a href="#" data-locuscompare-snp>Compare with GTEx eQTLs ›</a></div>' });
    return undefined;
  });
  document.addEventListener("click", (event) => {
    const link = event.composedPath().find((node) => node?.dataset && "locuscompareSnp" in node.dataset);
    if (!link || !state.locusCompareClick) return;
    event.preventDefault();
    const { track, id, position } = state.locusCompareClick;
    void openLocusCompare(track, { id, position });
  }, true);
}

window.GenomeCanvasDesktop = Object.freeze({
  snapshot: desktopStateSnapshot,
  search(query) { void searchLocation(query); return true; },
  // false while the browser is still starting, so the host loads the link URL instead
  openLink(query) { if (!state.browser) return false; void openLinkedLocation(query); return true; },
  selectGenome(genome) { void selectDesktopGenome(genome); return true; },
  selectWorkspace(workspaceId) { selectDesktopWorkspace(workspaceId); return true; },
  createWorkspace(name) { void createDesktopWorkspace(name); return true; },
  deleteWorkspace(workspaceId) { void deleteDesktopWorkspace(workspaceId); return true; },
  zoomIn() { state.browser?.zoomIn(); return true; },
  zoomOut() { state.browser?.zoomOut(); return true; },
  openServerFiles() { void openFileBrowser(); return true; },
  openSharedTracks() { void openSharedTracks(); return true; },
  openPublicData() { openPublicDataDialog(); return true; },
  openCustomReference() { showDialog("reference-dialog"); return true; },
  openFavorites() { void openFavoriteProfiles(); return true; },
  openLiftover() { void openLiftover(); return true; },
  openLocusCompare() { void openLocusCompare(); return true; },
  openGREAT() { openGREAT(); return true; },
  openAlphaGenome() { state.alphaGenome?.openPanel(); return Boolean(state.alphaGenome); },
  openAlphaGenomePredict() { state.alphaGenome?.openPredict(); return Boolean(state.alphaGenome); },
  saveTracksetFromView() { tracksetFromView(); return true; },
  openWorkspace() { void openWorkspaceChooser(); return true; },
  manageWorkspaces() { showWorkspaceGate(); return true; },
  share() { void shareCurrentView(); return true; },
  exportPNG() { void exportView("png"); return true; },
  exportFigure(format) { void exportView(String(format || "png")); return true; },
  reload() { window.location.reload(); return true; },
  // The native client owns the theme in desktop mode; this applies it without
  // saving a browser-side override.
  setTheme(theme) {
    if (theme !== "light" && theme !== "dark") return false;
    if (applyThemeFromHost) applyThemeFromHost(theme);
    else {
      document.documentElement.dataset.theme = theme;
      syncCanvasTheme();
    }
    return true;
  },
  setHighlight(enabled) { setHighlightMode(Boolean(enabled)); return true; },
  setHighlightColor(color) { setDesktopHighlightColor(color); return true; },
  clearHighlights() { clearHighlights(); return true; },
  removeTrack(index) { return removeDesktopTrack(index); },
  moveTrack(from, to) { return moveDesktopTrack(from, to); },
});

function escapeHTML(value) {
  return String(value).replace(/[&<>'"]/g, (character) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "'": "&#39;", '"': "&quot;" })[character]);
}

// Keys typed into a field, including IGV's own dialogs (in a shadow root, where document.activeElement is the host)
function isTypingTarget(event) {
  const editable = (element) => Boolean(element
    && (/^(input|select|textarea)$/i.test(element.tagName) || element.isContentEditable));
  let active = document.activeElement;
  while (active?.shadowRoot?.activeElement) active = active.shadowRoot.activeElement;
  return editable(active) || editable(event.composedPath?.()[0]);
}

// Enter in a filter box would submit its dialog's form (closing the dialog or running its default button)
function keepEnterInField(input) {
  input.addEventListener("keydown", (event) => { if (event.key === "Enter") event.preventDefault(); });
}

function bindEvents() {
  installPersistentScrollbars();
  $$("dialog").forEach((dialog) => {
    dialog.addEventListener("close", cleanDialogState);
    dialog.addEventListener("click", (event) => {
      if (event.target === dialog) dialog.close();
    });
  });
  $$('[data-close-dialog]').forEach((button) => button.addEventListener("click", () => closeDialog(button.dataset.closeDialog)));

  $("#server-files-button").addEventListener("click", openFileBrowser);
  $("#shared-tracks-button").addEventListener("click", openSharedTracks);
  ui.sharedSearch.addEventListener("input", renderSharedTracks);
  keepEnterInField(ui.sharedSearch);
  ui.sharedGenomeOnly.addEventListener("change", renderSharedTracks);
  ui.sharedNewOnly.addEventListener("change", renderSharedTracks);
  $("#shared-refresh-button").addEventListener("click", () => loadSharedTracks(true));
  ui.sharedSelectAll.addEventListener("click", () => {
    for (const item of visibleSharedTracks()) state.selectedShared.set(sharedKey(item), item);
    renderSharedTracks();
  });
  ui.sharedClear.addEventListener("click", () => {
    state.selectedShared.clear();
    renderSharedTracks();
  });
  ui.loadShared.addEventListener("click", loadSelectedSharedTracks);
  $("#shared-trackset-button").addEventListener("click", tracksetFromSharedSelection);
  $("#trackset-from-view").addEventListener("click", tracksetFromView);
  $("#trackset-form").addEventListener("submit", saveTrackset);
  $("#trackset-delete").addEventListener("click", deleteTrackset);
  $$('input[name="trackset-mode"]').forEach((input) => input.addEventListener("change", renderTracksetMembers));
  $("#trackset-add-search").addEventListener("input", renderTracksetAdd);
  $("#trackset-add-search").addEventListener("keydown", (event) => { if (event.key === "Enter") event.preventDefault(); });
  $("#trackset-add-view").addEventListener("click", () => {
    const added = addTracksetMembers(serverTracksInView().members);
    toast(added ? `Added ${added} track${added === 1 ? "" : "s"} from the view` : "The server tracks in view are already in the trackset", added ? "success" : "error");
  });
  $("#liftover-button").addEventListener("click", openLiftover);
  $("#locuscompare-button").addEventListener("click", () => openLocusCompare());
  $("#great-button").addEventListener("click", () => openGREAT());
  void detectGREAT();
  state.alphaGenome = installAlphaGenome({
    browser: () => state.browser,
    genome: () => state.currentGenome,
    loadTrack: (config) => loadConfiguredTrack(config),
    toast,
    setStatus,
    onChange: notifyDesktopHost,
    search: (locus) => state.browser.search(locus),
    highlight: (chr, start, end) => {
      state.highlights.push({ id: `alphagenome-${Date.now()}`, chr, start, end, color: normalizeHexColor(ui.highlightColor.value, DEFAULT_HIGHLIGHT_COLOR) });
      scheduleHighlightRender();
    },
  });
  $("#lc-go").addEventListener("click", () => runLocusCompare());
  $("#lc-source").addEventListener("change", () => { fillLocusCompareTissues(); $("#lc-gene").value = ""; });
  $("#lc-tissue").addEventListener("change", () => { $("#lc-gene").value = ""; void runLocusCompare(); });
  for (const id of ["lc-gene", "lc-ld", "lc-subset"]) $(`#${id}`).addEventListener("change", () => void runLocusCompare());
  // a lead SNP belongs to its region and track
  $("#lc-gwas").addEventListener("change", () => { $("#lc-lead").value = ""; void runLocusCompare(); });
  $("#lc-region").addEventListener("input", () => { $("#lc-lead").value = ""; });
  for (const id of ["lc-region", "lc-lead"]) $(`#${id}`).addEventListener("keydown", (event) => { if (event.key === "Enter") { event.preventDefault(); void runLocusCompare(); } });
  $("#lc-figure").addEventListener("mousemove", (event) => {
    const snp = locusCompareHit(event);
    const tip = $("#lc-tip");
    tip.hidden = !snp;
    $("#lc-figure").style.cursor = snp ? "pointer" : "";
    if (!snp) return;
    tip.innerHTML = snpTooltip(state.locusCompareData, snp);
    tip.style.left = `${Math.min(event.clientX + 14, window.innerWidth - 310)}px`;
    tip.style.top = `${event.clientY + 14}px`;
  });
  $("#lc-figure").addEventListener("mouseleave", () => { $("#lc-tip").hidden = true; });
  $("#lc-figure").addEventListener("click", (event) => {
    const snp = locusCompareHit(event);
    if (state.locusCompareBusy || !snp || snp.id === state.locusCompareData?.lead) return;
    $("#lc-tip").hidden = true;
    $("#lc-lead").value = snp.id;
    void runLocusCompare({ gene: state.locusCompareData.eqtl.gene });
  });
  $("#lc-goto").addEventListener("click", () => {
    const data = state.locusCompareData;
    const lead = data?.snps.find((item) => item.id === data.lead);
    if (!lead) return;
    closeDialog("locuscompare-dialog");
    void searchLocation(`${data.region.chrom}:${Math.max(1, lead.pos - 50000)}-${lead.pos + 50000}`);
  });
  $("#lc-svg").addEventListener("click", () => exportLocusCompare("svg"));
  $("#lc-png").addEventListener("click", () => exportLocusCompare("png"));
  $("#lc-pdf").addEventListener("click", () => exportLocusCompare("pdf"));
  $("#lc-tsv").addEventListener("click", () => exportLocusCompare("tsv"));
  ui.liftoverFrom.addEventListener("change", () => fillLiftoverTargets(ui.liftoverTo.value));
  $("#liftover-swap").addEventListener("click", () => {
    const [from, to] = [ui.liftoverFrom.value, ui.liftoverTo.value];
    if (!state.liftover?.pairs.some(([a, b]) => a === to && b === from)) return;
    ui.liftoverFrom.value = to;
    fillLiftoverTargets(from);
  });
  $$("[data-liftover-tab]").forEach((button) => button.addEventListener("click", () => switchLiftoverTab(button.dataset.liftoverTab)));
  $("#liftover-use-view").addEventListener("click", () => {
    const view = canonicalBuild(state.currentGenome);
    if (state.liftover?.pairs.some(([from]) => from === view)) { ui.liftoverFrom.value = view; fillLiftoverTargets(); }
    const loci = state.browser?.referenceFrameList?.map((frame) => frame.getLocusString?.()).filter(Boolean) || [];
    $("#liftover-regions").value = loci.join("\n") || ui.locus.value;
  });
  $("#liftover-regions-go").addEventListener("click", liftoverRegions);
  $("#liftover-file-go").addEventListener("click", liftoverFile);
  $("#url-track-button").addEventListener("click", openPublicDataDialog);
  $("#custom-reference-button").addEventListener("click", () => showDialog("reference-dialog"));
  $("#favorites-button").addEventListener("click", openFavoriteProfiles);
  $("#help-button").addEventListener("click", () => showDialog("help-dialog"));
  $("#share-button").addEventListener("click", shareCurrentView);
  $("#copy-share-button").addEventListener("click", copyShareLink);
  for (const button of document.querySelectorAll("#export-controls button")) button.addEventListener("click", () => exportView(button.dataset.format));
  $("#refresh-tracks").addEventListener("click", syncTracks);
  $("#load-selected-button").addEventListener("click", loadSelectedFiles);
  ui.selectAllFiles.addEventListener("click", selectAllVisibleFiles);
  ui.clearSelectedFiles.addEventListener("click", clearSelectedFiles);
  $("#url-form").addEventListener("submit", loadRemoteTrack);
  $("#reference-form").addEventListener("submit", loadCustomReference);
  $("#profile-form").addEventListener("submit", (event) => {
    event.preventDefault();
    saveFavoriteProfile();
  });
  $$("[data-public-tab]").forEach((button) => button.addEventListener("click", () => switchPublicDataTab(button.dataset.publicTab)));
  ui.hubCatalogSearch.addEventListener("input", renderHubCatalog);
  ui.hubTrackSearch.addEventListener("input", searchActiveHubTracks);
  keepEnterInField(ui.hubCatalogSearch);
  keepEnterInField(ui.hubTrackSearch);
  $("#inspect-custom-hub").addEventListener("click", inspectCustomHub);
  $("#custom-hub-url").addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      inspectCustomHub();
    }
  });
  $("#select-visible-hub-tracks").addEventListener("click", selectShownHubTracks);
  $("#clear-hub-tracks").addEventListener("click", clearSelectedHubTracks);
  ui.hubPrevPage.addEventListener("click", () => changeHubPage(-1));
  ui.hubNextPage.addEventListener("click", () => changeHubPage(1));
  ui.loadHubTracks.addEventListener("click", loadSelectedHubTracks);
  $("#save-profile-button").addEventListener("click", saveFavoriteProfile);
  $("#download-current-profile").addEventListener("click", downloadCurrentProfile);
  $("#import-profile-button").addEventListener("click", () => $("#import-profile-file").click());
  $("#import-profile-file").addEventListener("change", (event) => importFavoriteProfile(event.target.files?.[0]));

  ui.rootSelect.addEventListener("change", () => {
    state.selectedFiles.clear();
    updateSelectionSummary();
    loadDirectory(ui.rootSelect.value, "");
  });
  const jumpToPath = () => {
    const requested = ui.serverPath.value.trim();
    loadDirectory(ui.rootSelect.value, requested === "/" ? "" : requested);
  };
  $("#path-jump-button").addEventListener("click", jumpToPath);
  ui.serverPath.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      jumpToPath();
    }
  });
  ui.genome.addEventListener("change", async () => {
    if (ui.genome.value === "__custom__") {
      ui.genome.value = state.currentGenome;
      showDialog("reference-dialog");
      return;
    }
    try {
      await loadGenome(ui.genome.value, ui.genome.selectedOptions[0].textContent);
    } catch (error) {
      ui.genome.value = state.currentGenome;
      setStatus("Reference genome failed to load", "error");
      toast(`Could not load reference genome: ${error.message}`, "error");
    }
  });
  ui.locusForm.addEventListener("submit", (event) => {
    event.preventDefault();
    void searchLocation(ui.locus.value);
  });
  $("#zoom-in").addEventListener("click", () => state.browser?.zoomIn());
  $("#zoom-out").addEventListener("click", () => state.browser?.zoomOut());
  $("#center-guide-button").addEventListener("click", (event) => {
    state.centerGuide = !state.centerGuide;
    state.browser.doShowCenterLine = state.centerGuide;
    state.browser.setCenterLineVisibility?.(state.centerGuide);
    event.currentTarget.setAttribute("aria-pressed", String(state.centerGuide));
  });
  ui.highlightMode.addEventListener("click", () => setHighlightMode(!state.highlightMode));
  ui.highlightColor.addEventListener("input", () => {
    const color = normalizeHexColor(ui.highlightColor.value, DEFAULT_HIGHLIGHT_COLOR);
    $(".highlight-color span").style.background = color;
    if (state.highlightDraft) {
      state.highlightDraft.color = color;
      scheduleHighlightRender();
    }
    notifyDesktopHost();
  });
  ui.clearHighlights.addEventListener("click", clearHighlights);

  // Wide layouts collapse the rail in place (remembered per browser); compact
  // layouts slide it over the canvas.
  const compactLayout = window.matchMedia("(max-width: 900px)");
  const railToggle = $("#rail-toggle");
  const railIsOpen = () => (compactLayout.matches
    ? ui.workspace.classList.contains("rail-open")
    : !ui.workspace.classList.contains("rail-collapsed"));
  const updateRailToggle = () => railToggle.setAttribute("aria-expanded", String(railIsOpen()));
  const setRail = (open) => {
    if (compactLayout.matches) {
      ui.workspace.classList.toggle("rail-open", open);
    } else {
      ui.workspace.classList.toggle("rail-collapsed", !open);
      try { window.localStorage.setItem(RAIL_COLLAPSED_KEY, open ? "0" : "1"); } catch { /* storage disabled */ }
      // IGV.js sizes its viewports from a window resize listener.
      window.dispatchEvent(new Event("resize"));
    }
    updateRailToggle();
  };
  try {
    ui.workspace.classList.toggle("rail-collapsed", window.localStorage.getItem(RAIL_COLLAPSED_KEY) === "1");
  } catch { /* storage disabled */ }
  compactLayout.addEventListener?.("change", () => {
    ui.workspace.classList.remove("rail-open");
    updateRailToggle();
  });
  updateRailToggle();
  railToggle.addEventListener("click", () => setRail(!railIsOpen()));
  $("#close-rail").addEventListener("click", () => setRail(false));

  // Theme: follow the operating system until the user picks one. Picking the
  // theme the system already uses clears the override again.
  const systemDark = window.matchMedia("(prefers-color-scheme: dark)");
  const themeToggle = $("#theme-toggle");
  const applyTheme = (theme) => {
    document.documentElement.dataset.theme = theme;
    syncCanvasTheme();
    const next = theme === "dark" ? "light" : "dark";
    themeToggle.title = `Switch to ${next} theme`;
    themeToggle.setAttribute("aria-label", themeToggle.title);
    $('meta[name="theme-color"]')?.setAttribute("content", theme === "dark" ? "#2e3440" : "#f8f9fb");
  };
  const savedTheme = () => {
    try { return window.localStorage.getItem(THEME_KEY); } catch { return null; }
  };
  applyThemeFromHost = applyTheme;
  applyTheme(savedTheme() || (systemDark.matches ? "dark" : "light"));
  systemDark.addEventListener?.("change", (event) => {
    if (!savedTheme()) applyTheme(event.matches ? "dark" : "light");
  });
  themeToggle.addEventListener("click", () => {
    const theme = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    try {
      if (theme === (systemDark.matches ? "dark" : "light")) window.localStorage.removeItem(THEME_KEY);
      else window.localStorage.setItem(THEME_KEY, theme);
    } catch { /* storage disabled */ }
    applyTheme(theme);
  });

  $("#rail-scrim").addEventListener("click", () => setRail(false));

  document.addEventListener("keydown", (event) => {
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k" && !$("dialog[open]")) {
      event.preventDefault();
      ui.locus.focus();
      ui.locus.select();
      return;
    }
    if ($("dialog[open]") || isTypingTarget(event)) return;
    if (event.key === "/") {
      event.preventDefault();
      ui.locus.focus();
      ui.locus.select();
    } else if (event.key === "+" || event.key === "=") state.browser?.zoomIn();
    else if (event.key === "-") state.browser?.zoomOut();
    else if (event.key === "Escape" && state.highlightMode) setHighlightMode(false);
  });
}

initializeApplication().catch((error) => {
  document.body.classList.remove("workspace-pending");
  document.body.classList.add("workspace-selecting");
  ui.loading.innerHTML = `<span class="loader-mark">!</span><div><strong>Genome browser could not start</strong><small>${escapeHTML(error.message)}</small></div>`;
  $("#workspace-gate-status").textContent = error.message;
  setStatus("Startup failed", "error");
  toast(`Startup failed: ${error.message}`, "error");
});
