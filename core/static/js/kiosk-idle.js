// 60-second idle countdown timer for kiosk
(function() {
  const IDLE_TIMEOUT_SECONDS = 60;
  let remainingSeconds = IDLE_TIMEOUT_SECONDS;
  let timerInterval = null;

  function resetTimer() {
    remainingSeconds = IDLE_TIMEOUT_SECONDS;
  }

  function tick() {
    remainingSeconds--;
    if (remainingSeconds <= 0) {
      clearInterval(timerInterval);
      // Clear cart and redirect to welcome
      const clearForm = document.createElement('form');
      clearForm.method = 'POST';
      clearForm.action = '/cart/clear/';
      
      const csrfToken = document.querySelector('[name=csrfmiddlewaretoken]');
      if (csrfToken) {
        const input = document.createElement('input');
        input.type = 'hidden';
        input.name = 'csrfmiddlewaretoken';
        input.value = csrfToken.value;
        clearForm.appendChild(input);
      }
      document.body.appendChild(clearForm);
      clearForm.submit();
    }
  }

  // Listen to user activity
  ['mousedown', 'mousemove', 'keydown', 'touchstart', 'scroll'].forEach(evt => {
    window.addEventListener(evt, resetTimer, { passive: true });
  });

  timerInterval = setInterval(tick, 1000);
})();
