(() => {
  const input = document.querySelector('#fileInput');
  const dropzone = document.querySelector('#dropzone');
  const browse = document.querySelector('#browseButton');
  const remove = document.querySelector('#removeButton');
  const selected = document.querySelector('#selectedFile');
  const name = document.querySelector('#fileName');
  const size = document.querySelector('#fileSize');
  const button = document.querySelector('#compressButton');
  const progress = document.querySelector('#progress');
  const result = document.querySelector('#result');
  const error = document.querySelector('#error');
  const goalInput = document.querySelector('#goalInput');
  let file = null;
  let downloadUrl = null;

  const formatSize = (bytes) => {
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} КБ`;
    return `${(bytes / (1024 * 1024)).toFixed(2)} МБ`;
  };
  const clearMessages = () => {
    result.hidden = true;
    result.replaceChildren();
    error.hidden = true;
    error.textContent = '';
    if (downloadUrl) URL.revokeObjectURL(downloadUrl);
    downloadUrl = null;
  };
  const pickFile = (candidate) => {
    clearMessages();
    if (!candidate) return;
    if (!candidate.name.toLowerCase().endsWith('.pdf')) {
      error.textContent = 'Выберите файл с расширением .pdf.';
      error.hidden = false;
      return;
    }
    if (candidate.size > 120 * 1024 * 1024) {
      error.textContent = 'Размер файла превышает лимит 120 МБ.';
      error.hidden = false;
      return;
    }
    file = candidate;
    name.textContent = file.name;
    size.textContent = formatSize(file.size);
    selected.hidden = false;
    dropzone.hidden = true;
    button.disabled = false;
  };

  browse.addEventListener('click', (event) => { event.stopPropagation(); input.click(); });
  dropzone.addEventListener('click', (event) => {
    if (!event.target.closest('button')) input.click();
  });
  dropzone.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); input.click(); }
  });
  input.addEventListener('change', () => pickFile(input.files[0]));
  remove.addEventListener('click', () => {
    file = null;
    input.value = '';
    selected.hidden = true;
    dropzone.hidden = false;
    button.disabled = true;
    clearMessages();
  });
  for (const eventName of ['dragenter', 'dragover']) {
    dropzone.addEventListener(eventName, (event) => {
      event.preventDefault();
      dropzone.classList.add('dragging');
    });
  }
  for (const eventName of ['dragleave', 'drop']) {
    dropzone.addEventListener(eventName, (event) => {
      event.preventDefault();
      dropzone.classList.remove('dragging');
    });
  }
  dropzone.addEventListener('drop', (event) => pickFile(event.dataTransfer.files[0]));

  button.addEventListener('click', async () => {
    if (!file) return;
    const requestedGoal = Number(goalInput.value);
    if (!Number.isFinite(requestedGoal) || requestedGoal < 0.1 || requestedGoal > 120) {
      error.textContent = 'Укажите цель от 0,1 до 120 МБ.';
      error.hidden = false;
      goalInput.focus();
      return;
    }
    clearMessages();
    progress.hidden = false;
    button.disabled = true;
    try {
      const form = new FormData();
      form.append('file', file, file.name);
      const response = await fetch('/api/compress', { method: 'POST', body: form, cache: 'no-store' });
      if (!response.ok) {
        const payload = await response.json().catch(() => ({}));
        throw new Error(payload.error || 'Не удалось обработать PDF.');
      }
      const blob = await response.blob();
      const before = Number(response.headers.get('X-PDF-original')) || file.size;
      const after = Number(response.headers.get('X-PDF-result')) || blob.size;
      const saved = Number(response.headers.get('X-PDF-saved')) || 0;
      const goalMb = requestedGoal;
      const goalBytes = goalMb * 1024 * 1024;
      const reachedGoal = after <= goalBytes;
      const unchanged = response.headers.get('X-PDF-used-original') === '1';
      downloadUrl = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = downloadUrl;
      const base = file.name.replace(/\.pdf$/i, '') || 'document';
      link.download = `${base}_compressed.pdf`;

      result.className = `result${reachedGoal ? '' : ' warning'}`;
      const heading = document.createElement('div');
      heading.className = 'result-title';
      heading.textContent = reachedGoal
        ? (saved === 0 ? `Файл уже меньше ${goalMb.toLocaleString('ru-RU')} МБ` : `Цель достигнута — меньше ${goalMb.toLocaleString('ru-RU')} МБ`)
        : `Не удалось достичь ${goalMb.toLocaleString('ru-RU')} МБ без потери качества`;
      const detail = document.createElement('div');
      detail.className = 'result-detail';
      detail.textContent = saved === 0
        ? `Размер ${formatSize(after)}. Вероятно, PDF уже содержит сжатые фотографии или сканы.`
        : `Было ${formatSize(before)} · стало ${formatSize(after)} · сохранено ${formatSize(saved)}${reachedGoal ? '.' : '. Внутренние данные оптимизированы, фото и качество сохранены.'}`;
      link.className = 'download-link';
      link.textContent = 'Скачать PDF';
      result.append(heading, detail, link);
      result.hidden = false;
    } catch (err) {
      error.textContent = err.message || 'Что-то пошло не так. Попробуйте ещё раз.';
      error.hidden = false;
    } finally {
      progress.hidden = true;
      button.disabled = !file;
    }
  });
})();
