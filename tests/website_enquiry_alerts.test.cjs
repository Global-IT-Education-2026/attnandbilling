const assert = require('node:assert/strict');
const test = require('node:test');
const createWebsiteEnquiryAlerts = require('../static/js/website_enquiry_alerts.js');

function setup() {
  const storage = new Map();
  const elements = new Map();
  const toast = {
    shown: 0,
    visible: false,
    show() { this.shown++; this.visible = true; },
    hide() { this.visible = false; },
  };
  const browser = {
    document: {
      getElementById(id) {
        if (!elements.has(id)) {
          const classes = new Set();
          elements.set(id, {
            classes,
            classList: {toggle(name, enabled) { enabled ? classes.add(name) : classes.delete(name); }},
          });
        }
        return elements.get(id);
      },
    },
    localStorage: {
      getItem: key => storage.get(key) ?? null,
      setItem: (key, value) => storage.set(key, value),
    },
    bootstrap: {Toast: {getOrCreateInstance(element, options) {
      assert.equal(element, elements.get('website-enquiry-toast'));
      assert.equal(options.autohide, false);
      return toast;
    }}},
  };
  return {storage, elements, toast, browser};
}

test('first backlog and later arrivals show a persistent toast once per ID and scope', () => {
  const {storage, elements, toast, browser} = setup();
  const scope = [1, 10];
  const update = createWebsiteEnquiryAlerts(scope, browser);
  update({count: 1, latest_id: 12, oldest_minutes: 14});
  assert.equal(toast.shown, 1);
  assert.equal(storage.get('erp-website-enquiries:1:10'), '12');
  assert.equal(elements.get('website-enquiry-pill').hidden, false);
  toast.hide();

  update({count: 1, latest_id: 12, oldest_minutes: 15});
  assert.equal(toast.shown, 1);
  assert.equal(toast.visible, false);
  assert.ok(elements.get('website-enquiry-pill').classes.has('text-bg-danger'));
  assert.ok(elements.get('website-enquiry-banner').classes.has('alert-danger'));

  update({count: 2, latest_id: 15, oldest_minutes: 16});
  assert.equal(toast.shown, 2);
  const reload = createWebsiteEnquiryAlerts(scope, browser);
  reload({count: 2, latest_id: 15, oldest_minutes: 17});
  reload({count: 1, latest_id: 12, oldest_minutes: 18});
  reload({count: 0, latest_id: 0, oldest_minutes: 0});
  assert.equal(toast.shown, 2);
  assert.equal(toast.visible, false);
  assert.equal(elements.get('website-enquiry-pill').hidden, true);
  assert.equal(elements.get('website-enquiry-banner').hidden, true);
  assert.equal(storage.get('erp-website-enquiries:1:10'), '15');

  const other = createWebsiteEnquiryAlerts([2, 10], browser);
  other({count: 0, latest_id: 0, oldest_minutes: 0});
  assert.equal(storage.get('erp-website-enquiries:2:10'), '0');
  other({count: 1, latest_id: 3, oldest_minutes: 0});
  assert.equal(toast.shown, 3);
});
