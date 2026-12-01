const $ = (s) => document.querySelector(s);
let kind = "all", page = 1, currentQuery = "", total = 0, busy = false;

function toast(message) {
  const el = $("#toast"); el.textContent = message; el.classList.add("show");
  setTimeout(() => el.classList.remove("show"), 2600);
}
async function api(url, options={}) {
  const response = await fetch(url, {headers: {"Content-Type":"application/json"}, ...options});
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || `Request failed (${response.status})`);
  return data;
}
function esc(value="") {
  return String(value).replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
}
function card(item) {
  const title = esc(item.title);
  const year = esc(item.year || item.creator || "Internet Archive");
  return `<article class="media-card" data-id="${esc(item.identifier)}">
    <div class="cover"><img loading="lazy" src="${esc(item.image)}" alt="" onerror="this.style.display='none'">
      <span class="rights-pill">Open item</span>
    </div>
    <h3 title="${title}">${title}</h3><div class="sub">${year}</div>
  </article>`;
}
async function search(reset=true) {
  if (busy) return; busy = true;
  if (reset) { page=1; $("#results").innerHTML=""; }
  const nonMediaOnly = $("#non-media-only").checked;
  const categoryLabel = nonMediaOnly ? "non-media files" : (kind === "audiobooks" ? "audiobooks" : "archive videos");
  $("#result-label").textContent = currentQuery ? `Results for “${currentQuery}”` : `Popular ${categoryLabel}`;
  $("#load-more").classList.add("hidden");
  try {
    const language = $("#language-filter").value;
    const tag = $("#tag-filter").value.trim();
    const excludeGames = $("#exclude-games").checked;
    const excludeMediaFiles = $("#exclude-media-files").checked;
    const params = new URLSearchParams({q: currentQuery, kind, page, language, tag, exclude_games: String(excludeGames), non_media_only: String(nonMediaOnly), exclude_media_files: String(excludeMediaFiles)});
    const data = await api(`/api/search?${params.toString()}`);
    total = data.total || 0;
    $("#results").insertAdjacentHTML("beforeend", data.results.map(card).join(""));
    $("#result-count").textContent = `${total.toLocaleString()} indexed items`;
    $("#load-more").classList.toggle("hidden", $("#results").children.length >= total || !data.results.length);
    if (!data.results.length && reset) $("#results").innerHTML = `<div class="empty">No results found. Try a different search.</div>`;
  } catch(e) { $("#results").innerHTML = `<div class="empty">${esc(e.message)}</div>`; }
  busy = false;
}
async function showItem(id) {
  $("#modal").classList.remove("hidden");
  $("#detail-content").innerHTML = `<div class="empty">Loading item details…</div>`;
  try {
    const nonMediaOnly = $("#non-media-only").checked;
    const item = await api(`/api/item/${encodeURIComponent(id)}?kind=${encodeURIComponent(kind)}&non_media_only=${nonMediaOnly}`);
    const files = item.files.length ? item.files.map(f => `
      <div class="file-row"><div><strong>${f.downloaded ? '<span class="download-check" title="Already downloaded">✓</span> ' : ''}${esc(f.name)}</strong><small>${esc(f.format)} · ${f.size ? (f.size/1073741824).toFixed(2)+' GB' : 'Size unavailable'}${f.downloaded ? ' · Downloaded' : ''}</small></div>
      ${f.downloaded ? '<span class="downloaded-label">✓ Downloaded</span>' : `<button class="primary-btn add-file" data-name="${esc(f.name)}" data-id="${esc(id)}">Add to queue</button>`}
      </div>`).join("") : `<div class="empty">No supported files were found for this item.</div>`;
    $("#detail-content").innerHTML = `
      <div class="detail-head">
        <img src="${esc(item.image)}" alt="" onerror="this.style.visibility='hidden'">
        <div><div class="eyebrow">INTERNET ARCHIVE ITEM</div><h2>${esc(item.title)}</h2>
          <div class="muted">${esc(item.year)} ${item.creator ? "· "+esc(item.creator):""}</div>
          <p class="detail-description">${esc(item.description || "No description supplied by the archive.")}</p>
          <a class="hero-link" href="${esc(item.details)}" target="_blank" rel="noreferrer">View archive record ↗</a>
        </div>
      </div>
      <div class="rights-note"><strong>Rights information:</strong> ${esc(item.rights)}. This is informational; listed files can be queued for download.</div>
      <div class="download-category"><label for="media-type">Save this source as</label><select id="media-type"><option value="movie">Movie → Movies</option><option value="tv">TV show → Shows</option><option value="files" ${nonMediaOnly ? "selected" : ""}>Other files → Files</option>${kind === "audiobooks" ? '<option value="audiobook" selected>Audiobook → Audiobooks</option>' : ""}</select></div>
      <h3>Available files</h3><div class="file-list">${files}</div>`;
  } catch(e) { $("#detail-content").innerHTML = `<div class="empty">${esc(e.message)}</div>`; }
}
async function loadQueue() {
  try {
    const data = await api("/api/queue");
    const items = data.items || [];
    $("#queue-count").textContent = items.filter(x=>["active","waiting","queued","downloading"].includes(x.status)).length;
    if (!items.length) { $("#queue-list").innerHTML = `<div class="empty">Your download queue is empty.</div>`; return; }
    $("#queue-list").innerHTML = items.map(item => `
      <article class="queue-item">
        <div><div class="queue-title">${esc(item.title)}</div><div class="queue-sub">${esc(item.filename)} · ${item.total ? (item.total/1073741824).toFixed(2)+' GB' : 'Size pending'} · ${item.speed ? (item.speed/1048576).toFixed(2)+' MB/s' : '—'}</div>
          <div class="progress"><span style="width:${item.progress}%"></span></div>
          <div class="queue-sub">${item.status==="complete" ? "Completed" : esc(item.status)} · ${item.progress}% ${item.error ? "· "+esc(item.error):""}</div>
        </div>
        <div class="queue-actions">
          ${item.status==="active" ? `<button class="small-btn" data-action="pause" data-gid="${item.gid}">Pause</button>` : ""}
          ${item.status==="paused" ? `<button class="small-btn" data-action="resume" data-gid="${item.gid}">Resume</button>` : ""}
          <button class="small-btn" data-action="remove" data-gid="${item.gid}">Remove</button>
        </div>
      </article>`).join("");
  } catch(e) { $("#queue-list").innerHTML = `<div class="empty">${esc(e.message)}</div>`; }
}
let libraryItems = [];
function renderLibrary() {
  const filter = ($("#library-search").value || "").trim().toLowerCase();
  const items = libraryItems.filter(item =>
    `${item.title} ${item.filename} ${item.path}`.toLowerCase().includes(filter)
  );
  if (!items.length) {
    $("#library-list").innerHTML = `<div class="empty">${libraryItems.length ? "No downloaded files match that filter." : "Your library is empty. Completed downloads will appear here."}</div>`;
    return;
  }
  $("#library-list").innerHTML = items.map(item => `
    <article class="library-item">
      <div class="library-icon">✓</div>
      <div class="library-info">
        <div class="library-title">${esc(item.title)}</div>
        <div class="queue-sub">${esc(item.filename)}</div>
        <div class="queue-sub">${esc(item.path)} · ${(item.size/1073741824).toFixed(2)} GB · ${new Date(item.modified*1000).toLocaleDateString()}</div>
      </div>
      <span class="downloaded-label">Downloaded</span>
    </article>`).join("");
}
async function loadLibrary() {
  $("#library-list").innerHTML = `<div class="empty">Scanning downloads…</div>`;
  try {
    const data = await api("/api/library");
    libraryItems = data.items || [];
    $("#library-count").textContent = data.total || 0;
    renderLibrary();
  } catch(e) { $("#library-list").innerHTML = `<div class="empty">${esc(e.message)}</div>`; }
}
function view(name) {
  $("#discover-view").classList.toggle("hidden", name!=="discover");
  $("#queue-view").classList.toggle("hidden", name!=="queue");
  $("#library-view").classList.toggle("hidden", name!=="library");
  $("#settings-view").classList.toggle("hidden", name!=="settings");
  document.querySelectorAll(".nav-btn").forEach(b=>b.classList.toggle("active", b.dataset.view===name));
  if (name==="queue") loadQueue();
  if (name==="library") loadLibrary();
  if (name==="settings") loadIaSession();
}
document.querySelectorAll(".nav-btn").forEach(b=>b.addEventListener("click",()=>view(b.dataset.view)));

async function loadIaSession() {
  try {
    const data = await api("/api/ia-session");
    $("#ia-session-status").textContent = data.connected
      ? `Connected · imported ${new Date(data.updated_at + "Z").toLocaleString()}`
      : "Not connected";
    $("#ia-cookie-remove").disabled = !data.connected;
  } catch(e) { $("#ia-session-status").textContent = e.message; }
}
$("#ia-cookie-import").addEventListener("click", async () => {
  const file = $("#ia-cookie-file").files[0];
  if (!file) { toast("Choose a Netscape cookie file first"); return; }
  if (file.size > 65536) { toast("Cookie file must be smaller than 64 KB"); return; }
  const button = $("#ia-cookie-import");
  button.disabled = true; button.textContent = "Importing…";
  try {
    await api("/api/ia-session", {method:"POST", headers:{"Content-Type":"text/plain; charset=utf-8"}, body:await file.text()});
    $("#ia-cookie-file").value = "";
    toast("Internet Archive session imported");
    await loadIaSession();
  } catch(e) { toast(e.message); }
  finally { button.disabled = false; button.textContent = "Import session"; }
});
$("#ia-cookie-remove").addEventListener("click", async () => {
  try {
    await api("/api/ia-session", {method:"DELETE"});
    toast("Internet Archive session removed");
    await loadIaSession();
  } catch(e) { toast(e.message); }
});
document.querySelectorAll(".kind").forEach(b=>b.addEventListener("click",()=>{
  kind=b.dataset.kind; document.querySelectorAll(".kind").forEach(x=>x.classList.toggle("active",x===b)); search();
}));
$("#search-form").addEventListener("submit",e=>{e.preventDefault();currentQuery=$("#search-input").value.trim();search();});
["#language-filter", "#tag-filter", "#exclude-games", "#non-media-only", "#exclude-media-files"].forEach(selector => {
  const control = $(selector);
  control.addEventListener(control.tagName === "INPUT" && control.type === "search" ? "change" : "change", () => search());
});
$("#tag-filter").addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); search(); } });
$("#clear-filters").addEventListener("click", () => {
  $("#language-filter").value = "eng";
  $("#tag-filter").value = "";
  $("#exclude-games").checked = true;
  $("#non-media-only").checked = false;
  $("#exclude-media-files").checked = false;
  search();
});
$("#load-more").addEventListener("click",()=>{page++;search(false);});
$("#results").addEventListener("click",e=>{
  const card=e.target.closest(".media-card"); if(card) showItem(card.dataset.id);
});
$("#modal").addEventListener("click",async e=>{
  if(e.target.matches("[data-close]")) $("#modal").classList.add("hidden");
  const btn=e.target.closest(".add-file");
  if(btn) {
    btn.disabled=true; btn.textContent="Adding…";
    try { await api("/api/queue",{method:"POST",body:JSON.stringify({identifier:btn.dataset.id,filename:btn.dataset.name,media_type:$("#media-type").value})}); toast("Added to download queue"); btn.textContent="Added"; loadQueue(); }
    catch(err) { toast(err.message); btn.disabled=false; btn.textContent="Add to queue"; }
  }
});
$("#library-search").addEventListener("input", renderLibrary);
$("#library-refresh").addEventListener("click", loadLibrary);
$("#queue-list").addEventListener("click",async e=>{
  const btn=e.target.closest("[data-action]"); if(!btn)return;
  const action=btn.dataset.action, gid=btn.dataset.gid;
  try {
    if(action==="remove") await api(`/api/queue/${gid}`,{method:"DELETE"});
    else await api(`/api/queue/${gid}/${action}`,{method:"POST"});
    loadQueue();
  } catch(err) { toast(err.message); }
});
document.addEventListener("keydown",e=>{if(e.key==="Escape")$("#modal").classList.add("hidden");});
search();
setInterval(()=>{if(!$("#queue-view").classList.contains("hidden"))loadQueue();},4000);
