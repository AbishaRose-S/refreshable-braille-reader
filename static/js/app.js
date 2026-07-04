/**
 * app.js
 * ------
 * Handles all front-end interactivity:
 *   • Tab switching
 *   • Drag-and-drop + click-to-browse image upload
 *   • Form submissions (image upload & raw text)
 *   • Live Braille preview (debounced, calls /api/preview)
 *   • Result rendering
 *   • Status badge (calls /api/status)
 *   • Toast notifications
 */

"use strict";

// ── DOM references ────────────────────────────────────────────────────────────
const tabs           = document.querySelectorAll(".tab");
const tabPanels      = document.querySelectorAll(".tab-panel");

const dropZone       = document.getElementById("dropZone");
const fileInput      = document.getElementById("fileInput");
const imagePreviewWrap = document.getElementById("imagePreviewWrap");
const imagePreview   = document.getElementById("imagePreview");
const clearImageBtn  = document.getElementById("clearImage");
const uploadBtn      = document.getElementById("uploadBtn");
const uploadForm     = document.getElementById("uploadForm");

const textForm       = document.getElementById("textForm");
const textInput      = document.getElementById("textInput");
const charCount      = document.getElementById("charCount");
const textBtn        = document.getElementById("textBtn");

const previewInput   = document.getElementById("previewInput");
const liveBrailleBox = document.getElementById("liveBrailleBox");

const resultPanel          = document.getElementById("resultPanel");
const extractedTextSection = document.getElementById("extractedTextSection");
const extractedText        = document.getElementById("extractedText");
const brailleRaw           = document.getElementById("brailleRaw");
const brailleLines         = document.getElementById("brailleLines");
const esp32Response        = document.getElementById("esp32Response");

const spinner      = document.getElementById("spinner");
const spinnerLabel = document.getElementById("spinnerLabel");
const toast        = document.getElementById("toast");
const statusBadge  = document.getElementById("statusBadge");


// ── Tab switching ─────────────────────────────────────────────────────────────
tabs.forEach(tab => {
  tab.addEventListener("click", () => {
    tabs.forEach(t => t.classList.remove("active"));
    tabPanels.forEach(p => { p.classList.remove("active"); p.classList.add("hidden"); });
    tab.classList.add("active");
    const target = document.getElementById(`tab-${tab.dataset.tab}`);
    target.classList.remove("hidden");
    target.classList.add("active");
  });
});


// ── Toast ─────────────────────────────────────────────────────────────────────
let toastTimer = null;
function showToast(message, type = "info", duration = 3500) {
  toast.textContent = message;
  toast.className = `toast show toast--${type}`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toast.classList.remove("show"), duration);
}


// ── Spinner ───────────────────────────────────────────────────────────────────
function showSpinner(label = "Processing…") {
  spinnerLabel.textContent = label;
  spinner.classList.remove("hidden");
}
function hideSpinner() {
  spinner.classList.add("hidden");
}


// ── Status badge ──────────────────────────────────────────────────────────────
async function checkStatus() {
  try {
    const res = await fetch("/api/status");
    const data = await res.json();
    if (data.success) {
      const transport = data.esp32?.transport?.toUpperCase() ?? "WIFI";
      const configured = data.esp32?.configured ?? true;
      if (!configured) {
        statusBadge.textContent = `⚠️ ESP32 not configured`;
        statusBadge.classList.add("error");
        statusBadge.title = data.esp32?.hint ?? "Edit config.env with your ESP32 IP.";
      } else {
        statusBadge.textContent = `✅ ${transport}`;
        statusBadge.classList.add("ok");
        statusBadge.title = `ESP32 IP: ${data.esp32?.ip ?? data.esp32?.bt_port}`;
      }
    } else {
      throw new Error("non-success");
    }
  } catch {
    statusBadge.textContent = "⚠️ Offline";
    statusBadge.classList.add("error");
  }
}
checkStatus();


// ── Drag-and-drop helpers ─────────────────────────────────────────────────────
function applyFile(file) {
  if (!file || !file.type.startsWith("image/")) {
    showToast("Please select an image file.", "error");
    return;
  }
  const reader = new FileReader();
  reader.onload = e => {
    imagePreview.src = e.target.result;
    imagePreviewWrap.classList.remove("hidden");
    uploadBtn.disabled = false;
  };
  reader.readAsDataURL(file);
}

dropZone.addEventListener("click", () => fileInput.click());

dropZone.addEventListener("dragover", e => {
  e.preventDefault();
  dropZone.classList.add("dragging");
});
dropZone.addEventListener("dragleave", () => dropZone.classList.remove("dragging"));
dropZone.addEventListener("drop", e => {
  e.preventDefault();
  dropZone.classList.remove("dragging");
  const file = e.dataTransfer.files[0];
  if (file) {
    // Sync to hidden input via DataTransfer
    const dt = new DataTransfer();
    dt.items.add(file);
    fileInput.files = dt.files;
    applyFile(file);
  }
});

fileInput.addEventListener("change", () => {
  if (fileInput.files[0]) applyFile(fileInput.files[0]);
});

clearImageBtn.addEventListener("click", () => {
  fileInput.value = "";
  imagePreview.src = "";
  imagePreviewWrap.classList.add("hidden");
  uploadBtn.disabled = true;
  resultPanel.classList.add("hidden");
});


// ── Render result panel ───────────────────────────────────────────────────────
function renderResult(data, showExtracted = true) {
  // Extracted text (only for image upload)
  if (showExtracted && data.extracted_text) {
    extractedText.textContent = data.extracted_text;
    extractedTextSection.classList.remove("hidden");
  } else {
    extractedTextSection.classList.add("hidden");
  }

  // Raw braille
  brailleRaw.textContent = data.braille?.raw ?? "";

  // Lines list
  brailleLines.innerHTML = "";
  (data.braille?.lines ?? []).forEach(line => {
    const li = document.createElement("li");
    li.textContent = line;
    brailleLines.appendChild(li);
  });

  // ESP32 response
  if (data.esp32_error) {
    esp32Response.textContent = `⚠️ ESP32 not reachable:\n${data.esp32_error}`;
  } else {
    esp32Response.textContent = JSON.stringify(data.esp32_response, null, 2) ?? "—";
  }

  resultPanel.classList.remove("hidden");
  resultPanel.scrollIntoView({ behavior: "smooth", block: "start" });
}


// ── Image upload form ─────────────────────────────────────────────────────────
uploadForm.addEventListener("submit", async e => {
  e.preventDefault();
  if (!fileInput.files[0]) return;

  const formData = new FormData();
  formData.append("image", fileInput.files[0]);

  showSpinner("Running OCR & converting to Braille…");
  uploadBtn.disabled = true;

  try {
    const res  = await fetch("/api/upload", { method: "POST", body: formData });
    const data = await res.json();

    if (!data.success) {
      showToast(`Error: ${data.error}`, "error", 5000);
    } else {
      renderResult(data, true);
      showToast("✅ Done! Braille sent to ESP32.", "success");
    }
  } catch (err) {
    showToast(`Network error: ${err.message}`, "error", 5000);
  } finally {
    hideSpinner();
    uploadBtn.disabled = false;
  }
});


// ── Text form ─────────────────────────────────────────────────────────────────
textInput.addEventListener("input", () => {
  charCount.textContent = textInput.value.length;
});

textForm.addEventListener("submit", async e => {
  e.preventDefault();
  const text = textInput.value.trim();
  if (!text) { showToast("Please enter some text.", "error"); return; }

  showSpinner("Converting to Braille…");
  textBtn.disabled = true;

  try {
    const res  = await fetch("/api/text", {
      method:  "POST",
      headers: { "Content-Type": "application/json" },
      body:    JSON.stringify({ text }),
    });
    const data = await res.json();

    if (!data.success) {
      showToast(`Error: ${data.error}`, "error", 5000);
    } else {
      renderResult(data, false);
      showToast("✅ Braille sent to ESP32.", "success");
    }
  } catch (err) {
    showToast(`Network error: ${err.message}`, "error", 5000);
  } finally {
    hideSpinner();
    textBtn.disabled = false;
  }
});


// ── Live Braille preview (debounced) ──────────────────────────────────────────
let previewTimer = null;

previewInput.addEventListener("input", () => {
  clearTimeout(previewTimer);
  const value = previewInput.value;

  if (!value.trim()) {
    liveBrailleBox.innerHTML = '<p class="placeholder-text">Braille output will appear here…</p>';
    return;
  }

  previewTimer = setTimeout(async () => {
    try {
      const res  = await fetch(`/api/preview?text=${encodeURIComponent(value)}`);
      const data = await res.json();
      if (data.success) {
        liveBrailleBox.textContent = data.braille?.raw ?? "";
      }
    } catch {
      // silently ignore preview errors
    }
  }, 300);  // 300 ms debounce
});
