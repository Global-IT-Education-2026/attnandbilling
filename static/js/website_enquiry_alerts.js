function createWebsiteEnquiryAlerts(scope, browser = window) {
  const {document} = browser;
  const pill = document.getElementById('website-enquiry-pill');
  const toastElement = document.getElementById('website-enquiry-toast');
  const toastCount = document.getElementById('website-enquiry-toast-count');
  const banner = document.getElementById('website-enquiry-banner');
  const bannerSummary = document.getElementById('website-enquiry-banner-summary');
  const storageKey = 'erp-website-enquiries:' + scope.join(':');
  let lastSeenId = 0;

  return function updateWebsiteEnquiries(enquiries) {
    if (!enquiries) return;
    const {count, latest_id: latestId, oldest_minutes: age} = enquiries;
    const waiting = count > 0;
    const overdue = waiting && age >= 15;
    const summary = count + ' new website ' + (count === 1 ? 'enquiry' : 'enquiries') +
      ' waiting for follow-up';

    pill.hidden = !waiting;
    pill.textContent = waiting ? 'New Website · ' + count : 'New Website';
    pill.classList.toggle('text-bg-danger', overdue);
    pill.classList.toggle('text-bg-primary', !overdue);
    if (banner) {
      banner.classList.toggle('d-flex', waiting);
      banner.hidden = !waiting;
      banner.classList.toggle('alert-danger', overdue);
      banner.classList.toggle('alert-info', !overdue);
      bannerSummary.textContent = waiting ? summary + ' (' + age + 'm old)' : '';
    }

    let storedId = null;
    try {
      storedId = browser.localStorage.getItem(storageKey);
      lastSeenId = Math.max(lastSeenId, Number(storedId) || 0);
    } catch (error) {
      // Keep tracking announcements for this page when storage is unavailable.
    }

    const toast = browser.bootstrap?.Toast.getOrCreateInstance(toastElement, {autohide: false});
    toastCount.textContent = waiting ? summary : '';
    if (!waiting) {
      toast?.hide();
      if (storedId === null && lastSeenId === 0) {
        try { browser.localStorage.setItem(storageKey, '0'); } catch (error) {}
      }
      return;
    }
    if (latestId <= lastSeenId || !toast) return;

    toast.show();
    lastSeenId = latestId;
    try { browser.localStorage.setItem(storageKey, String(latestId)); } catch (error) {}
  };
}

if (typeof module !== 'undefined') module.exports = createWebsiteEnquiryAlerts;
