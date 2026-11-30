/* The result page.
 *
 * Polls until the job reaches a terminal state, backing off as it goes so a
 * forgotten open tab does not keep hitting the server every second.
 */
(function () {
  'use strict';

  var tag = document.currentScript || document.querySelector('script[data-job-id]');
  var job = {
    id: tag.getAttribute('data-job-id'),
    finished: tag.getAttribute('data-finished') === 'true'
  };
  var statusEl = document.getElementById('status');
  var dotEl = document.getElementById('dot');
  var transcriptEl = document.getElementById('transcript');
  var copyButton = document.getElementById('copy');

  var LABELS = {
    queued: 'Navbatda…',
    processing: 'Transkripsiya qilinmoqda…',
    completed: 'Tayyor',
    failed: 'Xatolik',
    cancelled: 'Bekor qilingan'
  };

  var delay = 1500;
  var MAX_DELAY = 10000;

  function setState(status, message) {
    statusEl.textContent = message || LABELS[status] || status;
    dotEl.removeAttribute('data-live');
    dotEl.removeAttribute('data-error');

    if (status === 'queued' || status === 'processing') {
      dotEl.setAttribute('data-live', 'true');
    } else if (status === 'failed' || status === 'cancelled') {
      dotEl.setAttribute('data-error', 'true');
    }
  }

  function showText(text) {
    if (text) {
      transcriptEl.textContent = text;
      transcriptEl.classList.remove('transcript--empty');
    } else {
      transcriptEl.textContent = 'Matn topilmadi.';
    }
  }

  function poll() {
    fetch('/jobs/' + job.id + '/status', {
      headers: { Accept: 'application/json' }
    })
      .then(function (response) {
        if (!response.ok) throw new Error('status ' + response.status);
        return response.json();
      })
      .then(function (data) {
        setState(data.status, data.error || null);

        if (data.finished) {
          if (data.status === 'completed') showText(data.text);
          return;
        }

        delay = Math.min(Math.round(delay * 1.3), MAX_DELAY);
        setTimeout(poll, delay);
      })
      .catch(function () {
        setState('failed', 'Holatni olishda xatolik.');
      });
  }

  copyButton.addEventListener('click', function () {
    var text = transcriptEl.textContent.trim();
    if (!text) return;

    navigator.clipboard.writeText(text).then(function () {
      var original = copyButton.textContent;
      copyButton.textContent = 'Nusxalandi';
      setTimeout(function () {
        copyButton.textContent = original;
      }, 1600);
    });
  });

  poll();
})();
