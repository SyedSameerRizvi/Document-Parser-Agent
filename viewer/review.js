import "./review.css";

// Viewer initialization and messages sent to the parent Streamlit app.
const $ = s => document.querySelector(s);
const paper = $("#paper"), viewport = $("#viewport"), nav = $("nav"), tabs = $("main>footer");
const status = $("#location"), zoom = $("#zoom").children;
const send = (type, fields) => parent.postMessage({isStreamlitMessage:true, type:"streamlit:" + type, ...fields}, "*");
const element = (tag, text) => Object.assign(document.createElement(tag), {textContent:text});
// Give the stacked mobile layout extra height for the issue list.
const mobile = matchMedia("(max-width:760px)");
const resize = () => send("setFrameHeight", {height: mobile.matches ? 750 : 640});
mobile.onchange = resize;
let current, items, selected, openTarget, scale = 1, fit = true;

// Request the Python preview if a browser renderer cannot open this file.
function fail(error) {
  console.error("Viewer failed", error);
  status.textContent = "Opening simplified preview…";
  send("setComponentValue", {value:"fallback", dataType:"json"});
}

// Fit the document to the available width unless the user chose a zoom level.
function setZoom(value) {
  fit = !value;
  scale = value || Math.min(1.25, Math.max(0.4, (viewport.clientWidth - 32) / paper.offsetWidth));
  paper.style.zoom = scale;
  zoom[1].textContent = Math.round(scale * 100) + "%";
  zoom[0].disabled = scale <= 0.4;
  zoom[2].disabled = scale >= 2.5;
}
// Keep manual zoom within bounds and recompute the fit when the panel resizes.
zoom[0].onclick = () => setZoom(Math.max(0.4, scale - 0.15));
zoom[1].onclick = () => setZoom();
zoom[2].onclick = () => setZoom(Math.min(2.5, scale + 0.15));
new ResizeObserver(() => { if (fit && paper.offsetWidth) setZoom(); }).observe(viewport);

// Share navigation controls between PDF pages and ranges of spreadsheet cells.
function controls(index, count, label, change) {
  nav.replaceChildren();
  if (count <= 1) return;
  for (const step of [-1, 1]) {
    const button = element("button", step < 0 ? "‹" : "›");
    button.title = (step < 0 ? "Previous " : "Next ") + label;
    button.setAttribute("aria-label", button.title);
    button.disabled = index + step < 0 || index + step >= count;
    button.onclick = () => change(index + step).catch(fail);
    if (step === 1) nav.append(element("span", (index + 1) + " / " + count));
    nav.append(button);
  }
}

// Use overlays or outlines so highlighting never shifts the document's text.
function flag(node, item) {
  if (!node) return;
  if (paper.querySelector(".docx-wrapper")) (item.nodes ??= []).push(node);
  node.classList.add("flag");
  if (!node.classList.contains("active")) node.style.setProperty("--mark", item.certain ? "#dc3344" : "#df8500");
  if (item === selected) node.classList.add("active");
}

// Scale page and image highlights from relative coordinates to the visible paper.
function box([x, y, right, bottom], item) {
  const node = element("div", "");
  node.className = "box";
  if (bottom - y > 0.5) node.classList.add("broad");
  Object.assign(node.style, {left:x*100+"%", top:y*100+"%", width:(right-x)*100+"%", height:(bottom-y)*100+"%"});
  paper.append(node);
  flag(node, item);
}

// Show the selected location and scroll its first visible mark into view.
function reveal(label) {
  setZoom(fit ? null : scale);
  paper.querySelectorAll("a").forEach(a => a.removeAttribute("href"));
  const active = paper.querySelector(".active");
  status.textContent = selected ? (active ? selected.where : "No exact location · " + selected.where) : label;
  status.title = status.textContent;
  viewport.scrollTo(0, 0);
  active?.scrollIntoView({block:"center", inline:"nearest"});
}

// Open the uploaded PDF with the local PDF.js worker or decode a standalone image.
async function pages(data, kind) {
  let pdf, serial = 0;
  if (kind === "PDF") {
    const {getDocument, GlobalWorkerOptions} = await import("pdfjs-dist/build/pdf.mjs");
    GlobalWorkerOptions.workerSrc = new URL("pdf.worker.js", import.meta.url).href;
    pdf = await getDocument({data, isEvalSupported:false}).promise;
  } else {
    const img = new Image();
    img.src = URL.createObjectURL(new Blob([data]));
    img.alt = "Uploaded image";
    await img.decode();
    URL.revokeObjectURL(img.src);
    paper.replaceChildren(img);
  }
  // Render only the requested page and discard results from older page requests.
  async function show(page = 1) {
    if (pdf) {
      const request = ++serial;
      const sheet = await pdf.getPage(page);
      // Limit canvas resolution on large pages to keep memory use manageable.
      const canvas = document.createElement("canvas");
      const view = sheet.getViewport({scale:1.4});
      const ratio = Math.min(2, Math.sqrt(12000000 / (view.width * view.height)));
      canvas.width = view.width * ratio;
      canvas.height = view.height * ratio;
      canvas.style.width = view.width + "px";
      canvas.setAttribute("aria-label", "Page " + page);
      await sheet.render({canvas, viewport:view, transform:[ratio,0,0,ratio,0,0]}).promise;
      if (request !== serial) return;
      paper.replaceChildren(canvas);
      controls(page - 1, pdf.numPages, "page", i => { selected = null; return show(i + 1); });
    }
    // Redraw the highlights that belong to the current page.
    paper.querySelectorAll(".box").forEach(n => n.remove());
    for (const item of items) for (const target of item.targets) {
      if (!pdf || target.page === page) box(target.box, item);
    }
    reveal(pdf ? "Page " + page : "Image");
  }
  return target => show(target?.page);
}

// Turn a one-based column index into an Excel label such as A or AA.
function letters(n) {
  return n ? letters(Math.floor((n-1)/26)) + String.fromCharCode(65+(n-1)%26) : "";
}

// Open the workbook or CSV using the saved values that the parser checked.
async function workbook(data, kind) {
  const {read, renderSheet} = await import("eatsheet");
  const book = await read(data, {format:kind.toLowerCase(), calculate:false});
  // Render a bounded range around the requested cell so large sheets stay navigable.
  const rows = 300, cols = 60;
  async function show({sheet, row = 1, col = 1} = {}) {
    const index = Math.max(0, book.sheets.findIndex(s => s.name === sheet));
    const s = book.sheets[index];
    const startRow = 1 + Math.floor((row-1)/rows)*rows;
    const startCol = 1 + Math.floor(((col || 1)-1)/cols)*cols;
    const across = Math.max(1, Math.ceil(s.columnCount/cols));
    controls(Math.floor((row-1)/rows)*across + (startCol-1)/cols, Math.ceil(s.rowCount/rows)*across, "range", i => {
      selected = null;
      return show({sheet:s.name, row:1+Math.floor(i/across)*rows, col:1+(i%across)*cols});
    });
    [...tabs.children].forEach((tab,i) => tab.setAttribute("aria-pressed", i === index));
    tabs.children[index]?.scrollIntoView({inline:"nearest",block:"nearest"});
    // renderSheet escapes workbook text and preserves cached values, merges and formats.
    paper.innerHTML = renderSheet(s, {startRow, startCol, rowCount:rows, colCount:cols});
    // Add the row gutter and column letters above the workbook's formatted cells.
    const table = paper.querySelector("table");
    const gutter = document.createElement("col");
    gutter.style.width = "44px";
    table.querySelector("colgroup").prepend(gutter);
    table.style.width = parseFloat(table.style.width) + 44 + "px";
    const head = table.createTHead().insertRow();
    head.append(element("th", ""));
    for (let c=startCol; c<startCol+cols && c<=s.columnCount; c++) {
      if (!s.column(c).hidden) head.append(element("th", letters(c)));
    }
    // Index visible cells by their original addresses so hidden rows do not shift the marks.
    let r = startRow;
    const cells = new Map(), lines = new Map();
    for (const tr of table.tBodies[0].rows) {
      while (s.row(r).hidden) r++;
      lines.set(r, tr);
      for (const td of tr.cells) cells.set(td.title.split(":")[0], td);
      tr.prepend(element("th", r++));
    }
    // Apply cell or whole-row highlights for the displayed worksheet.
    for (const item of items) for (const t of item.targets) {
      if (t.sheet && t.sheet !== s.name) continue;
      if (t.col) flag(cells.get(letters(t.col) + t.row), item);
      else flag(lines.get(t.row), item);
    }
    reveal(s.name);
  }
  // Add a tab for each Excel worksheet. CSV uploads have a single grid.
  if (kind === "XLSX") for (const s of book.sheets) {
    const tab = element("button", s.name);
    tab.onclick = () => { selected = null; show({sheet:s.name}).catch(fail); };
    tabs.append(tab);
  }
  return show;
}

// Render the Word document with tracked changes visible and embedded HTML disabled.
async function word(data) {
  const {renderAsync} = await import("docx-preview");
  await renderAsync(data, paper, null, {renderChanges:true, renderAltChunks:false, ignoreLastRenderedPageBreak:false});
  // Look up the original paragraph or header and footer text for each issue.
  const paragraphs = [...paper.querySelectorAll("article p")];
  for (const item of items) for (const {place,text} of item.targets) {
    const number = /^paragraph (\d+)$/.exec(place);
    let candidates = paragraphs;
    if (["header","footer"].includes(place)) candidates = [...paper.querySelectorAll(place + " p")];
    else if (!number && place !== "across several lines") continue;
    // Search by the quoted text if the rendered paragraph order differs from the file.
    const matches = p => p?.textContent.toLowerCase().includes(text.toLowerCase());
    let p = number ? paragraphs[Number(number[1])-1] : candidates[0];
    if (text && !matches(p)) p = candidates.find(matches);
    if (!p) continue;
    if (!text) { flag(p, item); continue; }
    // Word can split one phrase across differently formatted runs.
    let start = p.textContent.toLowerCase().indexOf(text.toLowerCase());
    let end = start + text.length;
    const walker = document.createTreeWalker(p, NodeFilter.SHOW_TEXT);
    const nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);
    for (const node of nodes) {
      const length = node.length;
      if (start < length && end > 0 && length) {
        const range = new Range();
        range.setStart(node, Math.max(start, 0));
        range.setEnd(node, Math.min(end, length));
        const mark = document.createElement("mark");
        range.surroundContents(mark);
        flag(mark, item);
      }
      start -= length;
      end -= length;
    }
  }
  // Reuse the rendered Word pages when the selected issue changes.
  return async () => {
    paper.querySelectorAll(".active").forEach(n => n.classList.remove("active"));
    selected?.nodes?.forEach(n => n.classList.add("active"));
    reveal("Word document");
  };
}

// Keep the selected issue button and the highlighted document location in sync.
function select(item) {
  selected = item;
  for (const i of items) i.button.setAttribute("aria-pressed", i === item);
  openTarget(item?.targets[0]).catch(fail);
}

// Build the issue list from the report, keeping document text as plain text.
async function render({kind, data, items:issues, result}) {
  items = issues;
  $("#format").textContent = kind;
  const list = $("aside");
  if (!items.length) list.append(element("h2", result === "Pass" ? "✓  No issues found" : "Checks incomplete"));
  // List confirmed problems first, followed by findings that need human review.
  for (const certain of [true,false]) {
    const group = items.filter(i => i.certain === certain);
    if (!group.length) continue;
    list.append(element("h2", certain ? "Issues (" + group.length + ")" : "Needs review (" + group.length + ")"));
    for (const item of group) {
      const button = item.button = document.createElement("button");
      const n = element("b", items.indexOf(item)+1);
      if (!certain) n.className = "review";
      button.append(n, element("strong", item.problem), element("span", item.why), element("small", item.where));
      button.onclick = () => { if (openTarget) select(item); };
      list.append(button);
    }
  }
  // Load the renderer for this format and open the first finding with a target.
  openTarget = kind === "DOCX" ? await word(data) :
    ["CSV","XLSX"].includes(kind) ? await workbook(data,kind) : await pages(data,kind);
  select(items.find(i => i.targets.length) || items[0]);
}

// Accept render messages from the parent frame and reset the viewer when the file changes.
window.addEventListener("message", ({source, data}) => {
  if (source !== parent || data.type !== "streamlit:render") return;
  document.documentElement.classList.toggle("dark", data.theme?.base === "dark");
  if (current === data.args.key) return;
  if (current) return location.reload();
  current = data.args.key;
  resize();
  render(data.args).catch(fail);
});
// Signal that the viewer is ready to receive its first document.
send("componentReady", {apiVersion:1});
