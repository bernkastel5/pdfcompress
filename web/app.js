(() => {
  const input = document.querySelector('#fileInput');
  const dropzone = document.querySelector('#dropzone');
  const browse = document.querySelector('#browseButton');
  const remove = document.querySelector('#removeButton');
  const selected = document.querySelector('#selectedFile');
  const name = document.querySelector('#fileName');
  const size = document.querySelector('#fileSize');
  const button = document.querySelector('#compressButton');
  const buttonLabel = button.querySelector('.button-label');
  const actionHint = document.querySelector('#actionHint');
  const progress = document.querySelector('#progress');
  const progressText = document.querySelector('#progressText');
  const result = document.querySelector('#result');
  const error = document.querySelector('#error');
  const goalInput = document.querySelector('#goalInput');
  const modeRadios = [...document.querySelectorAll('input[name="mode"]')];
  const modeOptions = [...document.querySelectorAll('.mode-option')];
  let file = null;
  let objectUrls = [];

  const formatSize = (bytes) => bytes < 1_000_000
    ? `${(bytes / 1_000).toFixed(0)} КБ`
    : `${(bytes / 1_000_000).toFixed(2)} МБ`;
  const currentMode = () => modeRadios.find((radio) => radio.checked)?.value || 'quality';
  const refreshMode = () => {
    const quality = currentMode() === 'quality';
    buttonLabel.textContent = quality ? 'Сжать к цели' : 'Сжать без потерь';
    actionHint.textContent = quality
      ? 'Фото могут измениться — сравните перед скачиванием.'
      : 'Изображения останутся без изменений; цель может быть не достигнута.';
    progressText.textContent = quality
      ? 'Ищем самый бережный вариант для целевого размера…'
      : 'Оптимизируем PDF без изменения изображений…';
    modeOptions.forEach((option) => option.classList.toggle('selected', option.querySelector('input').checked));
    clearMessages();
  };
  const clearMessages = () => {
    result.hidden = true;
    result.replaceChildren();
    error.hidden = true;
    error.textContent = '';
    objectUrls.forEach((url) => URL.revokeObjectURL(url));
    objectUrls = [];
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
  modeRadios.forEach((radio) => radio.addEventListener('change', refreshMode));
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
      form.append('target_mb', String(requestedGoal));
      form.append('mode', currentMode());
      const response = await fetch('/api/compress', { method: 'POST', body: form, cache: 'no-store' });
      if (!response.ok) {
        const payload = await response.json().catch(() => ({}));
        throw new Error(payload.error || 'Не удалось обработать PDF.');
      }
      const blob = await response.blob();
      const before = Number(response.headers.get('X-PDF-original')) || file.size;
      const after = Number(response.headers.get('X-PDF-result')) || blob.size;
      const saved = Number(response.headers.get('X-PDF-saved')) || 0;
      const imageCount = Number(response.headers.get('X-PDF-images')) || 0;
      const quality = Number(response.headers.get('X-PDF-quality')) || 0;
      const scale = Number(response.headers.get('X-PDF-scale')) || 1000;
      const goalMb = requestedGoal;
      const reachedGoal = after <= goalMb * 1_000_000;
      const qualityMode = currentMode() === 'quality';
      const outputUrl = URL.createObjectURL(blob);
      const originalUrl = URL.createObjectURL(file);
      objectUrls.push(outputUrl, originalUrl);
      const base = file.name.replace(/\.pdf$/i, '') || 'document';

      result.className = `result${reachedGoal && imageCount === 0 ? '' : ' warning'}`;
      const heading = document.createElement('div');
      heading.className = 'result-title';
      if (reachedGoal) {
        heading.textContent = saved === 0
          ? `Файл уже укладывается в ${goalMb.toLocaleString('ru-RU')} МБ`
          : `Цель ${goalMb.toLocaleString('ru-RU')} МБ достигнута`;
      } else {
        heading.textContent = `До ${goalMb.toLocaleString('ru-RU')} МБ сжать не удалось`;
      }
      const detail = document.createElement('div');
      detail.className = 'result-detail';
      detail.textContent = `Было ${formatSize(before)} · стало ${formatSize(after)} · сохранено ${formatSize(saved)}.`;
      const note = document.createElement('div');
      note.className = 'result-detail quality-note';
      if (imageCount > 0) {
        note.textContent = `Перекодировано изображений: ${imageCount}; JPEG-качество ${quality}/100, разрешение ${Math.round(scale / 10)}% от исходного. Проверьте мелкий текст в сравнении ниже.`;
      } else if (qualityMode && !reachedGoal) {
        note.textContent = 'Подходящие для безопасной перекодировки фотографии не найдены. В этом файле могут быть сканы с масками, нестандартным цветом или векторное содержимое.';
      } else if (!qualityMode) {
        note.textContent = 'Изображения не перекодировались: выбран строгий режим без потери качества.';
      } else {
        note.textContent = 'Цель достигнута только за счёт lossless-оптимизации; изображения не менялись.';
      }
      const link = document.createElement('a');
      link.href = outputUrl;
      link.download = `${base}_compressed.pdf`;
      link.className = 'download-link';
      link.textContent = 'Скачать PDF после проверки';

      const preview = document.createElement('div');
      preview.className = 'preview-grid';
      for (const [label, url] of [['Оригинал', originalUrl], ['После сжатия', outputUrl]]) {
        const cell = document.createElement('div');
        cell.className = 'preview-cell';
        const caption = document.createElement('div');
        caption.className = 'preview-caption';
        caption.textContent = label;
        const frame = document.createElement('iframe');
        frame.title = label;
        frame.src = url;
        cell.append(caption, frame);
        preview.append(cell);
      }
      result.append(heading, detail, note, link, preview);
      result.hidden = false;
    } catch (err) {
      error.textContent = err.message || 'Что-то пошло не так. Попробуйте ещё раз.';
      error.hidden = false;
    } finally {
      progress.hidden = true;
      button.disabled = !file;
    }
  });

  refreshMode();
})();
