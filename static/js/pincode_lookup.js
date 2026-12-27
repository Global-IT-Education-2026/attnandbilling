/* Student address lookup. Post-office choice fills the existing locality field. */
(function () {
  const pin = document.getElementById('pincode_field');
  const officeSelect = document.getElementById('post_office_field');
  const spinner = document.getElementById('pincode_spinner');
  const status = document.getElementById('pincode_status');
  const fields = {
    locality: document.getElementById('locality_field'),
    city: document.getElementById('city_field'),
    state: document.getElementById('state_field')
  };
  if (!pin || !officeSelect || !fields.locality || !fields.city || !fields.state) return;

  let timer;
  let controller;
  let generation = 0;
  let offices = [];
  const managed = new Map();
  const normalized = value => String(value || '').trim().toLowerCase();

  function message(text, error) {
    status.textContent = text;
    status.style.color = error ? '#dc3545' : '#198754';
  }
  function resetChoices(label) {
    offices = [];
    officeSelect.replaceChildren();
    const option = document.createElement('option');
    option.value = '';
    option.textContent = label;
    officeSelect.appendChild(option);
    officeSelect.disabled = true;
  }
  function fill(key, value) {
    if (!value) return;
    const field = fields[key];
    if (key === 'state') {
      let option = Array.from(field.options).find(o => normalized(o.value) === normalized(value));
      if (!option) {
        option = document.createElement('option');
        option.value = value;
        option.textContent = value;
        field.appendChild(option);
      }
      value = option.value;
    }
    field.value = value;
    managed.set(key, value);
  }
  function applyOffice(office) {
    Object.keys(fields).forEach(key => fill(key, office[key]));
    message('Address filled from ' + office.name + '. You can edit it if needed.', false);
  }
  // Manual corrections belong to the user and survive later failed/partial lookups.
  Object.entries(fields).forEach(([key, field]) => {
    ['input', 'change'].forEach(event => field.addEventListener(event, () => managed.delete(key)));
  });
  officeSelect.addEventListener('change', function () {
    if (this.value === '') return;
    const office = offices[Number(this.value)];
    if (office) applyOffice(office);
  });

  async function lookup(value, version, preserveExisting) {
    const snapshot = Object.fromEntries(Object.entries(fields).map(([key, field]) => [key, field.value]));
    controller = new AbortController();
    try {
      const response = await fetch(pin.dataset.lookupUrl + '?pincode=' + encodeURIComponent(value), {
        headers: { 'X-Requested-With': 'XMLHttpRequest' }, signal: controller.signal
      });
      const data = await response.json();
      if (version !== generation || pin.value.trim() !== value) return;
      if (!response.ok || !data.success || !Array.isArray(data.post_offices) || !data.post_offices.length) {
        throw new Error(data.error || 'PIN lookup failed. Please fill the address manually.');
      }
      resetChoices('Select a post office');
      offices = data.post_offices;
      offices.forEach((office, index) => {
        const option = document.createElement('option');
        option.value = String(index);
        option.textContent = [office.name, office.branch_type, office.city].filter(Boolean).join(' — ');
        officeSelect.appendChild(option);
      });
      officeSelect.disabled = false;

      const mayFill = key => fields[key].value === snapshot[key] && (!preserveExisting || !snapshot[key]);
      const savedMatch = offices.findIndex(office =>
        normalized(office.locality) === normalized(fields.locality.value) &&
        (!fields.city.value || normalized(office.city) === normalized(fields.city.value)) &&
        (!fields.state.value || normalized(office.state) === normalized(fields.state.value)));
      const selected = savedMatch >= 0 && preserveExisting ? savedMatch : (offices.length === 1 ? 0 : -1);
      if (selected >= 0) {
        officeSelect.value = String(selected);
        Object.keys(fields).forEach(key => {
          if (mayFill(key)) fill(key, offices[selected][key]);
        });
        message('Post office: ' + offices[selected].name + '. Address fields remain editable.', false);
      } else {
        ['city', 'state'].forEach(key => {
          if (offices.every(office => normalized(office[key]) === normalized(offices[0][key])) && mayFill(key)) {
            fill(key, offices[0][key]);
          }
        });
        message('Select a post office to fill Locality, City / District / Town and State.', false);
      }
    } catch (error) {
      if (version !== generation || error.name === 'AbortError') return;
      resetChoices('Lookup unavailable — enter address manually');
      message(error instanceof SyntaxError ? 'PIN lookup failed. Please fill the address manually.' :
        (error.message || 'PIN lookup failed. Please fill the address manually.'), true);
    } finally {
      if (version === generation) spinner.style.display = 'none';
    }
  }

  pin.addEventListener('input', function () {
    const value = this.value.replace(/[^0-9]/g, '').slice(0, 6);
    this.value = value;
    const version = ++generation;
    clearTimeout(timer);
    if (controller) controller.abort();
    resetChoices('Enter a six-digit PIN code');
    managed.forEach((lastValue, key) => {
      if (fields[key].value === lastValue) fields[key].value = '';
    });
    managed.clear();
    message('', false);
    spinner.style.display = 'none';
    if (/^[1-9][0-9]{5}$/.test(value)) {
      spinner.style.display = 'inline';
      timer = setTimeout(() => lookup(value, version, false), 400);
    }
  });
  // Populate choices on edit/validation redisplay without replacing saved values.
  if (/^[1-9][0-9]{5}$/.test(pin.value.trim())) {
    spinner.style.display = 'inline';
    lookup(pin.value.trim(), generation, true);
  }
})();
