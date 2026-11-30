/* Recording and uploading.
 *
 * The browser enforces nothing that matters: the length shown while recording
 * is a courtesy, and the server measures the real duration from the bytes it
 * receives. Stopping at the limit here just saves the visitor from uploading
 * something that would be refused.
 */
(function () {
  'use strict';

  // Read from this tag's own data attributes. Nothing is set by an inline
  // script, which lets the page ship a Content-Security-Policy that refuses
  // inline JavaScript outright instead of allowing it for one line of config.
  var tag = document.currentScript || document.querySelector('script[data-csrf-token]');
  var config = {
    csrfField: tag.getAttribute('data-csrf-field'),
    csrfToken: tag.getAttribute('data-csrf-token')
  };
  var maxSeconds = parseInt(tag.getAttribute('data-max-seconds'), 10) || 60;

  var recordButton = document.getElementById('record');
  var timerEl = document.getElementById('timer');
  var hintEl = document.getElementById('record-hint');
  var dropEl = document.getElementById('drop');
  var fileInput = document.getElementById('file');
  var statusEl = document.getElementById('status');
  var dotEl = document.getElementById('dot');

  var recorder = null;
  var chunks = [];
  var startedAt = 0;
  var ticker = null;
  var busy = false;

  function setStatus(message, state) {
    statusEl.textContent = message;
    dotEl.removeAttribute('data-live');
    dotEl.removeAttribute('data-error');
    if (state === 'live') dotEl.setAttribute('data-live', 'true');
    if (state === 'error') dotEl.setAttribute('data-error', 'true');
  }

  function format(seconds) {
    var m = Math.floor(seconds / 60);
    var s = Math.floor(seconds % 60);
    return (m < 10 ? '0' : '') + m + ':' + (s < 10 ? '0' : '') + s;
  }

  function setBusy(value) {
    busy = value;
    recordButton.disabled = value;
    fileInput.disabled = value;
  }

  /* ---------- sending ---------- */

  function send(blob, filename, source) {
    if (busy) return;
    setBusy(true);
    setStatus('Yuborilmoqda…', 'live');

    var form = new FormData();
    form.append('audio', blob, filename);
    form.append('source', source);
    form.append(config.csrfField, config.csrfToken);

    fetch('/jobs', { method: 'POST', body: form })
      .then(function (response) {
        return response.json().then(function (body) {
          return { ok: response.ok, status: response.status, body: body };
        });
      })
      .then(function (result) {
        if (result.ok) {
          setStatus('Qabul qilindi. Natija sahifasiga o‘tilmoqda…', 'live');
          window.location.href = result.body.url;
          return;
        }

        var message = result.body.message || 'Xatolik yuz berdi.';
        setStatus(message, 'error');
        setBusy(false);

        // The server decides where a refusal leads: out of trials sends
        // the visitor to sign up, out of minutes sends them to top up.
        if (result.body.action_url) {
          var link = document.createElement('a');
          link.href = result.body.action_url;
          link.textContent = ' ' + (result.body.action_label || 'Davom etish');
          statusEl.appendChild(link);
        }
      })
      .catch(function () {
        setStatus('Tarmoqda xatolik. Qayta urinib ko‘ring.', 'error');
        setBusy(false);
      });
  }

  /* ---------- recording ---------- */

  function pickMimeType() {
    var candidates = [
      'audio/webm;codecs=opus',
      'audio/webm',
      'audio/ogg;codecs=opus',
      'audio/mp4'
    ];
    for (var i = 0; i < candidates.length; i++) {
      if (window.MediaRecorder && MediaRecorder.isTypeSupported(candidates[i])) {
        return candidates[i];
      }
    }
    return '';
  }

  function stopTicker() {
    if (ticker) {
      clearInterval(ticker);
      ticker = null;
    }
  }

  function startRecording() {
    if (!navigator.mediaDevices || !window.MediaRecorder) {
      setStatus('Bu brauzer ovoz yozishni qo‘llab-quvvatlamaydi.', 'error');
      return;
    }

    navigator.mediaDevices
      .getUserMedia({ audio: true })
      .then(function (stream) {
        var mimeType = pickMimeType();
        recorder = mimeType
          ? new MediaRecorder(stream, { mimeType: mimeType })
          : new MediaRecorder(stream);

        chunks = [];
        recorder.ondataavailable = function (event) {
          if (event.data && event.data.size > 0) chunks.push(event.data);
        };

        recorder.onstop = function () {
          stopTicker();
          stream.getTracks().forEach(function (track) {
            track.stop();
          });

          var type = recorder.mimeType || 'audio/webm';
          var blob = new Blob(chunks, { type: type });
          var extension = type.indexOf('ogg') !== -1
            ? 'ogg'
            : type.indexOf('mp4') !== -1
              ? 'm4a'
              : 'webm';

          recordButton.setAttribute('data-state', 'idle');
          recordButton.setAttribute('aria-label', 'Yozishni boshlash');
          send(blob, 'yozuv.' + extension, 'recording');
        };

        recorder.start();
        startedAt = Date.now();
        recordButton.setAttribute('data-state', 'recording');
        recordButton.setAttribute('aria-label', 'Yozishni to‘xtatish');
        hintEl.textContent = 'To‘xtatish uchun bosing';
        setStatus('Yozilmoqda…', 'live');

        ticker = setInterval(function () {
          var elapsed = (Date.now() - startedAt) / 1000;
          timerEl.textContent = format(elapsed);

          if (elapsed >= maxSeconds) {
            timerEl.setAttribute('data-over', 'true');
            stopRecording();
          }
        }, 200);
      })
      .catch(function () {
        setStatus('Mikrofonga ruxsat berilmadi.', 'error');
      });
  }

  function stopRecording() {
    if (recorder && recorder.state !== 'inactive') {
      recorder.stop();
    }
    stopTicker();
    hintEl.textContent = 'Mikrofondan yozing';
  }

  recordButton.addEventListener('click', function () {
    if (recordButton.getAttribute('data-state') === 'recording') {
      stopRecording();
    } else {
      timerEl.removeAttribute('data-over');
      timerEl.textContent = '00:00';
      startRecording();
    }
  });

  /* ---------- uploading ---------- */

  fileInput.addEventListener('change', function () {
    if (fileInput.files && fileInput.files[0]) {
      var file = fileInput.files[0];
      send(file, file.name, 'upload');
    }
  });

  ['dragenter', 'dragover'].forEach(function (name) {
    dropEl.addEventListener(name, function (event) {
      event.preventDefault();
      dropEl.setAttribute('data-active', 'true');
    });
  });

  ['dragleave', 'drop'].forEach(function (name) {
    dropEl.addEventListener(name, function (event) {
      event.preventDefault();
      dropEl.removeAttribute('data-active');
    });
  });

  dropEl.addEventListener('drop', function (event) {
    var files = event.dataTransfer && event.dataTransfer.files;
    if (files && files[0]) {
      send(files[0], files[0].name, 'upload');
    }
  });
})();
