// Auto-refresh staff orders queue every 6 seconds
(function() {
  const REFRESH_INTERVAL_MS = 6000;

  function fetchQueue() {
    fetch('/staff/orders/', {
      headers: {
        'X-Requested-With': 'XMLHttpRequest'
      }
    })
    .then(response => {
      if (response.ok) {
        return response.text();
      }
      throw new Error('Network response was not ok');
    })
    .then(html => {
      const container = document.getElementById('orders-queue-container');
      if (container) {
        container.innerHTML = html;
      }
    })
    .catch(err => {
      console.warn('Queue auto-refresh skipped:', err);
    });
  }

  setInterval(fetchQueue, REFRESH_INTERVAL_MS);
})();
