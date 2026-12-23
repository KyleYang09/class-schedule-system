(function () {
  var forms = document.querySelectorAll('form[data-pending]');

  document.querySelectorAll('.auth-form').forEach(function (form) {
    form.querySelectorAll('.auth-form__row, .auth-form__check, .auth-form__submit, .auth-form__aside').forEach(function (step, index) {
      step.style.setProperty('--auth-delay', Math.min(index, 6) * 65 + 'ms');
    });

    form.querySelectorAll('.auth-form__row').forEach(function (row, rowIndex) {
      var field = row.querySelector('input:not([type="hidden"]), select, textarea');
      var errors = row.querySelectorAll('.auth-form__error');
      if (!field || !errors.length) return;

      field.setAttribute('aria-invalid', 'true');
      var describedBy = (field.getAttribute('aria-describedby') || '').split(/\s+/).filter(Boolean);
      errors.forEach(function (error, errorIndex) {
        if (!error.id) error.id = 'field-error-' + rowIndex + '-' + errorIndex;
        describedBy.push(error.id);
      });
      field.setAttribute('aria-describedby', Array.from(new Set(describedBy)).join(' '));
    });
  });

  var errorTarget = document.querySelector('.auth-form__error-summary, .auth-form__alert[role="alert"]');
  if (errorTarget) errorTarget.focus();
  else {
    var firstInvalidField = document.querySelector('.auth-form [aria-invalid="true"]');
    if (firstInvalidField) firstInvalidField.focus();
  }

  var auth = document.querySelector('.auth');
  if (auth) {
    auth.addEventListener('click', function (event) {
      var link = event.target.closest('.auth__foot a[data-auth-transition]');
      if (!link || event.defaultPrevented || event.button !== 0
        || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      var destination = new URL(link.href, window.location.href);
      if (destination.origin !== window.location.origin) return;

      event.preventDefault();
      auth.classList.add('auth--leaving-' + link.dataset.authTransition);
      window.setTimeout(function () { window.location.assign(destination.href); }, 290);
    });
  }

  function reset() {
    // 換頁動畫會把內容淡出；按上一頁從瀏覽器快取還原時，要讓內容重新出現
    if (auth) auth.classList.remove('auth--leaving-forward', 'auth--leaving-back');
    forms.forEach(function (form) {
      var button = form.querySelector('button[type="submit"]');
      if (button && button.dataset.label) {
        button.textContent = button.dataset.label;
        button.disabled = false;
        button.removeAttribute('aria-busy');
      }
    });
  }

  forms.forEach(function (form) {
    form.addEventListener('keydown', function (event) {
      if (event.key !== 'Enter' || event.isComposing || event.target.tagName === 'TEXTAREA') return;
      var fields = Array.from(form.querySelectorAll(
        'input:not([type="hidden"]):not([type="submit"]):not([type="button"]):not([type="checkbox"]):not([type="radio"]), select',
      )).filter(function (field) {
        return !field.disabled && !field.closest('[hidden]');
      });
      var index = fields.indexOf(event.target);
      if (index < 0) return;

      event.preventDefault();
      if (index < fields.length - 1) fields[index + 1].focus();
      else if (typeof form.requestSubmit === 'function') form.requestSubmit();
      else form.submit();
    });

    form.addEventListener('submit', function (event) {
      var button = form.querySelector('button[type="submit"]');
      if (!button || button.disabled) {
        event.preventDefault();
        return;
      }
      button.dataset.label = button.textContent;
      button.textContent = form.dataset.pending;
      button.setAttribute('aria-busy', 'true');
      setTimeout(function () { button.disabled = true; }, 0);
    });
  });

  // 同一個信箱 10 秒內只能寄一次，太早按會得到 429，所以先倒數再開放
  document.querySelectorAll('form[data-wait]').forEach(function (form) {
    var button = form.querySelector('button[type="submit"]');
    var label = button.textContent;
    var endsAt = Date.now() + Number(form.dataset.wait) * 1000;
    button.disabled = true;

    (function tick() {
      var seconds = Math.ceil((endsAt - Date.now()) / 1000);
      if (seconds > 0) {
        button.textContent = seconds + ' 秒後可重新寄送';
        window.setTimeout(tick, 250);
        return;
      }
      button.textContent = label;
      button.disabled = false;
    })();
  });

  window.addEventListener('pageshow', function (event) {
    if (event.persisted) reset();
  });
})();
