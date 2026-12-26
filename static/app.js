const fetchForm = document.getElementById("fetch-form");
const urlInput = document.getElementById("youtube-url");
const pasteBtn = document.getElementById("paste-btn");
const clearBtn = document.getElementById("clear-btn");
const fetchBtn = document.getElementById("fetch-btn");
const fetchSpinner = document.getElementById("fetch-spinner");
const errorBanner = document.getElementById("error-banner");

const previewSection = document.getElementById("preview-section");
const thumbImg = document.getElementById("thumb-img");
const durationBadge = document.getElementById("duration-badge");
const downloadThumbLink = document.getElementById("download-thumb-link");
const sourceAudioPill = document.getElementById("source-audio-pill");

const metaTitle = document.getElementById("meta-title");
const metaArtist = document.getElementById("meta-artist");
const metaAlbum = document.getElementById("meta-album");
const embedThumbCheckbox = document.getElementById("embed-thumb");
const squareCoverCheckbox = document.getElementById("square-cover");
const qualityGrid = document.getElementById("quality-grid");
const convertBtn = document.getElementById("convert-btn");

const progressPanel = document.getElementById("progress-panel");
const progressStage = document.getElementById("progress-stage");
const progressPct = document.getElementById("progress-pct");
const progressFill = document.getElementById("progress-fill");
const stepPills = Array.from(document.querySelectorAll(".step-pill"));

const resultPanel = document.getElementById("result-panel");
const resultFilename = document.getElementById("result-filename");
const resultMeta = document.getElementById("result-meta");
const finalDownloadLink = document.getElementById("final-download-link");

const historySection = document.getElementById("history-section");
const historyList = document.getElementById("history-list");

let currentVideo = null;
let pollTimer = null;

function showError(msg) {
  errorBanner.textContent = msg;
  errorBanner.classList.remove("hidden");
}

function hideError() {
  errorBanner.textContent = "";
  errorBanner.classList.add("hidden");
}

function formatBytes(bytes) {
  if (!bytes) return "";
  const mb = bytes / (1024 * 1024);
  return `${mb.toFixed(2)} MB`;
}

function updateQualityCards() {
  const options = qualityGrid.querySelectorAll(".quality-option");
  options.forEach((opt) => {
    const radio = opt.querySelector("input[type='radio']");
    opt.classList.toggle("active", radio.checked);
  });

  const selected = qualityGrid.querySelector("input[name='quality']:checked")?.value;
  const isOriginal = selected === "original";
  embedThumbCheckbox.disabled = isOriginal;
  squareCoverCheckbox.disabled = isOriginal || !embedThumbCheckbox.checked;
}

qualityGrid.addEventListener("change", updateQualityCards);
embedThumbCheckbox.addEventListener("change", updateQualityCards);

urlInput.addEventListener("input", () => {
  clearBtn.classList.toggle("hidden", !urlInput.value.trim());
});

clearBtn.addEventListener("click", () => {
  urlInput.value = "";
  clearBtn.classList.add("hidden");
  urlInput.focus();
});

pasteBtn.addEventListener("click", async () => {
  try {
    const text = await navigator.clipboard.readText();
    if (text) {
      urlInput.value = text.trim();
      clearBtn.classList.remove("hidden");
    }
  } catch {
    showError("Clipboard permission denied — please paste with Ctrl+V.");
  }
});

function setPipelineStep(status) {
  const order = ["downloading", "converting", "tagging", "ready"];
  const currentIdx = order.indexOf(status);
  stepPills.forEach((pill, idx) => {
    pill.classList.remove("active", "done");
    if (currentIdx === -1) return;
    if (idx < currentIdx || status === "ready") {
      pill.classList.add("done");
    } else if (idx === currentIdx) {
      pill.classList.add("active");
    }
  });
}

async function parseJsonSafe(res, fallbackMsg) {
  const text = await res.text();
  try {
    return JSON.parse(text);
  } catch {
    throw new Error(
      `Server returned HTTP ${res.status} (non-JSON response). Render may have timed out, restarted, or still be waking up — please retry or check Render logs.`
    );
  }
}

fetchForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  hideError();

  const url = urlInput.value.trim();
  if (!url) {
    showError("Please paste a YouTube video URL.");
    return;
  }

  if (pollTimer) {
    clearInterval(pollTimer);
    pollTimer = null;
  }

  fetchBtn.disabled = true;
  fetchSpinner.classList.remove("hidden");
  fetchBtn.querySelector(".btn-text").textContent = "Analyzing...";
  resultPanel.classList.add("hidden");
  progressPanel.classList.add("hidden");

  try {
    const res = await fetch("/api/info", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url }),
    });
    const data = await parseJsonSafe(res, "Failed to analyze video.");
    if (!res.ok) {
      throw new Error(data.error || "Failed to analyze video.");
    }

    currentVideo = data;
    const proxiedThumb = data.thumbnail
      ? `/api/thumbnail?url=${encodeURIComponent(data.thumbnail)}&name=${encodeURIComponent(data.title || "cover")}`
      : "";

    thumbImg.src = proxiedThumb || "";
    durationBadge.textContent = data.duration_string || "0:00";

    if (proxiedThumb) {
      downloadThumbLink.href = `${proxiedThumb}&download=1`;
      downloadThumbLink.classList.remove("hidden");
    } else {
      downloadThumbLink.classList.add("hidden");
    }

    const src = data.source_audio || {};
    const srcParts = [
      src.codec ? src.codec.toUpperCase() : null,
      src.asr ? `${(src.asr / 1000).toFixed(1)} kHz` : null,
      src.abr ? `${src.abr} kbps` : null,
    ].filter(Boolean);
    sourceAudioPill.textContent = srcParts.length
      ? `Source: ${srcParts.join(" · ")}`
      : "Source: Best Audio";

    metaTitle.value = data.title || "";
    metaArtist.value = data.artist || "";
    metaAlbum.value = data.album || "";

    previewSection.classList.remove("hidden");
    updateQualityCards();
  } catch (err) {
    showError(err.message);
  } finally {
    fetchBtn.disabled = false;
    fetchSpinner.classList.add("hidden");
    fetchBtn.querySelector(".btn-text").textContent = "Analyze Video";
  }
});

function addToHistory(job) {
  historySection.classList.remove("hidden");
  const li = document.createElement("li");
  li.className = "history-item";

  const infoDiv = document.createElement("div");
  const titleDiv = document.createElement("div");
  titleDiv.className = "history-item-title";
  titleDiv.textContent = job.filename;

  const subDiv = document.createElement("div");
  subDiv.className = "history-item-sub";
  const details = [
    job.artist || "Unknown Artist",
    formatBytes(job.file_size),
    job.thumbnail_embedded ? "Cover Art Embedded" : "Audio Only",
  ].filter(Boolean);
  subDiv.textContent = details.join(" · ");

  infoDiv.appendChild(titleDiv);
  infoDiv.appendChild(subDiv);

  const link = document.createElement("a");
  link.href = job.download_url;
  link.className = "secondary-btn";
  link.textContent = "Download";
  link.setAttribute("download", job.filename);

  li.appendChild(infoDiv);
  li.appendChild(link);
  historyList.prepend(li);
}

convertBtn.addEventListener("click", async () => {
  if (!currentVideo) return;
  hideError();

  const quality = qualityGrid.querySelector("input[name='quality']:checked")?.value || "320k";
  convertBtn.disabled = true;
  resultPanel.classList.add("hidden");
  progressPanel.classList.remove("hidden");
  progressStage.textContent = "Starting conversion...";
  progressPct.textContent = "2%";
  progressFill.style.width = "2%";
  setPipelineStep("downloading");

  try {
    const res = await fetch("/api/convert", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        url: currentVideo.webpage_url || urlInput.value.trim(),
        title: metaTitle.value.trim(),
        artist: metaArtist.value.trim(),
        album: metaAlbum.value.trim(),
        thumbnail_url: currentVideo.thumbnail,
        quality,
        embed_thumbnail: embedThumbCheckbox.checked,
        square_cover: squareCoverCheckbox.checked,
      }),
    });
    const startData = await parseJsonSafe(res, "Could not start conversion.");
    if (!res.ok) {
      throw new Error(startData.error || "Could not start conversion.");
    }

    const jobId = startData.job_id;
    pollTimer = setInterval(async () => {
      try {
        const statusRes = await fetch(`/api/status/${jobId}`);
        const statusData = await parseJsonSafe(statusRes, "Failed to read conversion status.");
        if (!statusRes.ok) {
          throw new Error(statusData.error || "Failed to read conversion status.");
        }

        progressStage.textContent = statusData.stage_label || "Processing...";
        const pct = Math.max(0, Math.min(100, statusData.progress || 0));
        progressPct.textContent = `${pct}%`;
        progressFill.style.width = `${pct}%`;
        setPipelineStep(statusData.status);

        if (statusData.status === "ready") {
          clearInterval(pollTimer);
          pollTimer = null;
          convertBtn.disabled = false;

          resultFilename.textContent = statusData.filename;
          const sizeStr = formatBytes(statusData.file_size);
          const tagNote = statusData.thumbnail_embedded
            ? "ID3v2.3 Title, Artist, Album & HD Cover Art embedded"
            : "Original source stream";
          resultMeta.textContent = [sizeStr, tagNote].filter(Boolean).join(" · ");
          finalDownloadLink.href = statusData.download_url;
          finalDownloadLink.setAttribute("download", statusData.filename);
          resultPanel.classList.remove("hidden");

          addToHistory(statusData);

          // Automatically trigger browser download
          const autoLink = document.createElement("a");
          autoLink.href = statusData.download_url;
          autoLink.download = statusData.filename;
          document.body.appendChild(autoLink);
          autoLink.click();
          autoLink.remove();
        } else if (statusData.status === "error") {
          clearInterval(pollTimer);
          pollTimer = null;
          convertBtn.disabled = false;
          showError(statusData.error || "Conversion failed.");
        }
      } catch (err) {
        clearInterval(pollTimer);
        pollTimer = null;
        convertBtn.disabled = false;
        showError(err.message);
      }
    }, 450);
  } catch (err) {
    convertBtn.disabled = false;
    showError(err.message);
  }
});
