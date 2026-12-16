(() => {
  "use strict";

  const form = document.getElementById("convert-form");
  const dropzone = document.getElementById("dropzone");
  const fileInput = document.getElementById("pdf-input");
  const dropzoneEmpty = document.getElementById("dropzone-empty");
  const dropzoneSelected = document.getElementById("dropzone-selected");
  const selectedFilename = document.getElementById("selected-filename");
  const selectedFilesize = document.getElementById("selected-filesize");
  const clearFileBtn = document.getElementById("clear-file-btn");
  const convertBtn = document.getElementById("convert-btn");
  const convertBtnLabel = document.getElementById("convert-btn-label");
  const errorBanner = document.getElementById("error-banner");

  const progressSection = document.getElementById("progress-section");
  const progressStage = document.getElementById("progress-stage");
  const progressPercent = document.getElementById("progress-percent");
  const progressFill = document.getElementById("progress-fill");
  const progressBarRole = document.getElementById("progress-bar-role");
  const progressPages = document.getElementById("progress-pages");
  const progressElapsed = document.getElementById("progress-elapsed");

  const resultSection = document.getElementById("result-section");
  const resultFilename = document.getElementById("result-filename");
  const downloadBtn = document.getElementById("download-btn");
  const resetBtn = document.getElementById("reset-btn");

  const statPages = document.getElementById("stat-pages");
  const statOcr = document.getElementById("stat-ocr");
  const statChapters = document.getElementById("stat-chapters");
  const statImages = document.getElementById("stat-images");
  const statWords = document.getElementById("stat-words");
  const statSize = document.getElementById("stat-size");

  const maxUploadMb = Number(form.dataset.maxMb || "100");

  let selectedFile = null;
  let activeEventSource = null;
  let pollTimer = null;
  let elapsedTimer = null;
  let startedAtMs = 0;

  function formatBytes(bytes) {
    if (!bytes || bytes < 1024) return `${bytes || 0} B`;
    const kb = bytes / 1024;
    if (kb < 1024) return `${kb.toFixed(1)} KB`;
    return `${(kb / 1024).toFixed(2)} MB`;
  }

  function showError(message) {
    errorBanner.textContent = message;
    errorBanner.classList.remove("hidden");
  }

  function clearError() {
    errorBanner.textContent = "";
    errorBanner.classList.add("hidden");
  }

  function setFile(file) {
    clearError();
    if (!file) {
      selectedFile = null;
      fileInput.value = "";
      dropzoneEmpty.classList.remove("hidden");
      dropzoneSelected.classList.add("hidden");
      convertBtn.disabled = true;
      return;
    }

    if (!file.name.toLowerCase().endsWith(".pdf")) {
      showError("Por favor, selecione um arquivo com extensão .pdf.");
      return;
    }

    if (file.size > maxUploadMb * 1024 * 1024) {
      showError(`O arquivo excede o limite máximo de ${maxUploadMb} MB.`);
      return;
    }

    selectedFile = file;
    selectedFilename.textContent = file.name;
    selectedFilesize.textContent = formatBytes(file.size);
    dropzoneEmpty.classList.add("hidden");
    dropzoneSelected.classList.remove("hidden");
    convertBtn.disabled = false;
    resultSection.classList.add("hidden");
  }

  function stopMonitoring() {
    if (activeEventSource) {
      activeEventSource.close();
      activeEventSource = null;
    }
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
    if (elapsedTimer) {
      clearInterval(elapsedTimer);
      elapsedTimer = null;
    }
  }

  function setUiBusy(isBusy) {
    convertBtn.disabled = isBusy || !selectedFile;
    convertBtnLabel.textContent = isBusy ? "Convertendo..." : "Converter para EPUB";
    clearFileBtn.disabled = isBusy;
  }

  function updateProgressBar(percent, stageText, pagesText) {
    const clamped = Math.max(0, Math.min(100, Math.round(percent)));
    progressFill.style.width = `${clamped}%`;
    progressPercent.textContent = `${clamped}%`;
    progressBarRole.setAttribute("aria-valuenow", String(clamped));
    if (stageText) progressStage.textContent = stageText;
    if (pagesText !== undefined) progressPages.textContent = pagesText;
  }

  function startElapsedClock() {
    startedAtMs = Date.now();
    progressElapsed.textContent = "0s";
    elapsedTimer = setInterval(() => {
      const secs = Math.floor((Date.now() - startedAtMs) / 1000);
      progressElapsed.textContent = secs >= 60
        ? `${Math.floor(secs / 60)}m ${secs % 60}s`
        : `${secs}s`;
    }, 1000);
  }

  function handleJobSnapshot(job) {
    if (!job) return;

    const pagesInfo =
      job.total_pages > 0
        ? `Página ${Math.min(job.current_page || 0, job.total_pages)} de ${job.total_pages}`
        : "Analisando documento...";

    updateProgressBar(job.progress || 0, job.stage || "Processando...", pagesInfo);

    if (job.status === "completed") {
      stopMonitoring();
      setUiBusy(false);
      progressSection.classList.add("hidden");
      showResult(job);
    } else if (job.status === "failed") {
      stopMonitoring();
      setUiBusy(false);
      progressSection.classList.add("hidden");
      showError(job.error || "Não foi possível converter este PDF.");
    }
  }

  function showResult(job) {
    const stats = job.stats || {};
    resultFilename.textContent = job.output_filename || "livro.epub";
    downloadBtn.href = job.download_url || `/api/jobs/${job.job_id}/download`;
    downloadBtn.setAttribute("download", job.output_filename || "livro.epub");

    statPages.textContent = String(stats.processed_pages ?? stats.total_pages ?? 0);
    statOcr.textContent = String(stats.ocr_pages ?? 0);
    statChapters.textContent = String(stats.chapters_count ?? 0);
    statImages.textContent = String(stats.images_count ?? 0);
    statWords.textContent = Number(stats.word_count || 0).toLocaleString("pt-BR");
    statSize.textContent = formatBytes(stats.output_size_bytes || 0);

    resultSection.classList.remove("hidden");
    resultSection.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  function startPollingFallback(jobId) {
    if (pollTimer) return;
    let consecutiveErrors = 0;
    pollTimer = setInterval(async () => {
      try {
        const res = await fetch(`/api/jobs/${encodeURIComponent(jobId)}`, {
          cache: "no-store",
        });
        if (!res.ok) {
          throw new Error(`HTTP ${res.status}`);
        }
        consecutiveErrors = 0;
        const job = await res.json();
        handleJobSnapshot(job);
      } catch (err) {
        consecutiveErrors += 1;
        if (consecutiveErrors >= 6) {
          stopMonitoring();
          setUiBusy(false);
          progressSection.classList.add("hidden");
          showError(
            "Conexão perdida com o servidor durante o processamento. Tente novamente ou reduza o intervalo de páginas."
          );
        }
      }
    }, 1200);
  }

  function monitorJob(jobId) {
    if (typeof EventSource !== "undefined") {
      activeEventSource = new EventSource(`/api/jobs/${encodeURIComponent(jobId)}/stream`);
      activeEventSource.onmessage = (event) => {
        try {
          const job = JSON.parse(event.data);
          handleJobSnapshot(job);
        } catch (_e) {
          // Ignore malformed keepalive frames
        }
      };
      activeEventSource.onerror = () => {
        if (activeEventSource) {
          activeEventSource.close();
          activeEventSource = null;
        }
        startPollingFallback(jobId);
      };
    } else {
      startPollingFallback(jobId);
    }
  }

  function buildFormData() {
    const fd = new FormData();
    fd.append("file", selectedFile);
    fd.append("title", document.getElementById("opt-title").value.trim());
    fd.append("author", document.getElementById("opt-author").value.trim());
    fd.append("language", document.getElementById("opt-language").value);
    fd.append("ocr_mode", document.getElementById("opt-ocr-mode").value);
    fd.append("start_page", document.getElementById("opt-start-page").value.trim());
    fd.append("end_page", document.getElementById("opt-end-page").value.trim());

    const checkboxes = form.querySelectorAll('input[type="checkbox"]');
    checkboxes.forEach((cb) => {
      fd.append(cb.name, cb.checked ? "true" : "false");
    });
    return fd;
  }

  // Dropzone events
  dropzone.addEventListener("click", (e) => {
    if (e.target === clearFileBtn || clearFileBtn.contains(e.target)) return;
    fileInput.click();
  });

  dropzone.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      fileInput.click();
    }
  });

  fileInput.addEventListener("change", () => {
    if (fileInput.files && fileInput.files[0]) {
      setFile(fileInput.files[0]);
    }
  });

  ["dragenter", "dragover"].forEach((evName) => {
    dropzone.addEventListener(evName, (e) => {
      e.preventDefault();
      e.stopPropagation();
      dropzone.classList.add("drag-over");
    });
  });

  ["dragleave", "drop"].forEach((evName) => {
    dropzone.addEventListener(evName, (e) => {
      e.preventDefault();
      e.stopPropagation();
      dropzone.classList.remove("drag-over");
    });
  });

  dropzone.addEventListener("drop", (e) => {
    const files = e.dataTransfer && e.dataTransfer.files;
    if (files && files[0]) {
      setFile(files[0]);
    }
  });

  clearFileBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    stopMonitoring();
    setFile(null);
    progressSection.classList.add("hidden");
    resultSection.classList.add("hidden");
  });

  resetBtn.addEventListener("click", () => {
    stopMonitoring();
    setFile(null);
    progressSection.classList.add("hidden");
    resultSection.classList.add("hidden");
    window.scrollTo({ top: 0, behavior: "smooth" });
  });

  // Form submission using XHR for real upload progress + SSE for conversion progress
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    if (!selectedFile) {
      showError("Selecione um arquivo PDF antes de iniciar a conversão.");
      return;
    }

    clearError();
    stopMonitoring();
    resultSection.classList.add("hidden");
    progressSection.classList.remove("hidden");
    setUiBusy(true);
    startElapsedClock();
    updateProgressBar(1, "Enviando arquivo PDF para o servidor...", "Upload em andamento...");

    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/convert", true);

    xhr.upload.onprogress = (ev) => {
      if (ev.lengthComputable) {
        const uploadPct = Math.round((ev.loaded / ev.total) * 100);
        // Reserve 0..8% visually for upload before server processing begins
        const visualPct = Math.max(1, Math.round((uploadPct / 100) * 8));
        updateProgressBar(
          visualPct,
          `Enviando PDF (${uploadPct}%)...`,
          `${formatBytes(ev.loaded)} / ${formatBytes(ev.total)}`
        );
      }
    };

    xhr.onload = () => {
      let data = {};
      try {
        data = JSON.parse(xhr.responseText || "{}");
      } catch (_err) {
        data = {};
      }

      if (xhr.status >= 200 && xhr.status < 300 && data.job_id) {
        updateProgressBar(Math.max(5, data.progress || 5), data.stage || "Iniciando conversão...", "Preparando páginas...");
        monitorJob(data.job_id);
      } else {
        stopMonitoring();
        setUiBusy(false);
        progressSection.classList.add("hidden");
        showError(data.error || `Erro ao enviar o arquivo (HTTP ${xhr.status}).`);
      }
    };

    xhr.onerror = () => {
      stopMonitoring();
      setUiBusy(false);
      progressSection.classList.add("hidden");
      showError("Erro de rede ao enviar o arquivo. Verifique se o servidor está ativo.");
    };

    xhr.send(buildFormData());
  });
})();
