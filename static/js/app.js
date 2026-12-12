const one = (selector, root = document) => root.querySelector(selector);
const all = (selector, root = document) => root.querySelectorAll(selector);

function showToast(message) {
  const box = document.createElement('div');
  box.textContent = message;
  one('.toasts').append(box);
  setTimeout(() => box.remove(), 5000);
}
all('.toasts div').forEach(el => setTimeout(() => el.remove(), 4500));
const flash = sessionStorage.getItem('notice');
if (flash) {
  sessionStorage.removeItem('notice');
  showToast(flash);
}

function toggleMenu(id, open) {
  document.getElementById(id).classList.toggle('open', open);
  all('[data-menu="' + id + '"]').forEach(button => button.setAttribute('aria-expanded', open));
}
all('[data-menu]').forEach(button => {
  button.disabled = false;
  button.addEventListener('click', () => {
    const id = button.dataset.menu;
    toggleMenu(id, !document.getElementById(id).classList.contains('open'));
  });
});
document.addEventListener('keydown', event => {
  if (event.key === 'Escape') all('nav.open, aside.open').forEach(el => toggleMenu(el.id, false));
});


// Keep the button's original dimensions until the next page is ready.
all('form[method="post"]:not([data-action])').forEach(form => {
  form.addEventListener('submit', event => {
    if (form.hasAttribute('aria-busy')) return event.preventDefault();
    const button = event.submitter || one('button', form);
    if (!button || button.name) return;
    form.setAttribute('aria-busy', 'true');
    button.disabled = true;
    if (form.hasAttribute('data-demo')) {
      button.style.width = button.offsetWidth + 'px';
      button.textContent = 'Opening demo…';
    }
  });
});
window.addEventListener('pageshow', event => {
  if (event.persisted && one('form[aria-busy], .receipt-form')) location.reload();
});

// Preserve table semantics while displaying row labels on narrow screens.
all('table').forEach(table => {
  const headers = Array.from(all('th', table), cell => cell.textContent);
  all('tbody tr', table).forEach(row => {
    Array.from(row.cells).forEach((cell, index) => {
      if (headers[index]) cell.dataset.label = headers[index];
    });
  });
});

const drop = one('.drop');
if (drop) {
  const input = one('input', drop);
  input.addEventListener('change', () => {
    one('strong', drop).textContent = input.files[0]?.name || 'Drop a CSV here or choose a file';
    one('#summary').textContent = '';
  });
  drop.addEventListener('dragover', event => {
    event.preventDefault();
    drop.classList.add('over');
  });
  drop.addEventListener('dragleave', () => drop.classList.remove('over'));
  drop.addEventListener('drop', event => {
    event.preventDefault();
    drop.classList.remove('over');
    if (event.dataTransfer.files.length !== 1) return showToast('Choose one CSV file.');
    input.files = event.dataTransfer.files;
    input.dispatchEvent(new Event('change'));
  });
}

all('form[data-action]').forEach(form => form.addEventListener('submit', async event => {
  event.preventDefault();
  const button = one('button', form);
  if (button.disabled) return;
  const action = form.dataset.action;
  const original = button.innerHTML;
  button.style.minWidth = button.offsetWidth + 'px';
  button.disabled = true;
  button.textContent = {analysis:'Checking…', train:'Training…', import:'Importing…', resolve:'Saving…'}[action];
  try {
    const response = await fetch(form.action, {method: 'POST', body: new FormData(form)});
    if (response.redirected) return location.assign(response.url);
    if (!response.headers.get('content-type')?.includes('application/json')) {
      throw new Error('Unable to save. Refresh the page and try again.');
    }
    const result = await response.json();
    if (action === 'import') {
      const output = one('#summary');
      output.classList.toggle('error', !result.success);
      output.textContent = result.success
        ? result.created + ' added, ' + result.updated + ' updated. Risk scores refreshed.'
        : [result.error || result.detail, ...(result.errors || [])].join('\n');
      if (result.success) {
        form.reset();
        one('strong', drop).textContent = 'Drop a CSV here or choose a file';
      }
      return;
    }
    if (!result.success) throw new Error(result.error || result.detail || 'Please try again.');
    const messages = {
      analysis: result.items_scored + ' products and ' + result.orders_scored + ' orders checked. ' + result.alerts_created + ' new alerts.',
      resolve: 'Alert resolved.',
      train: 'Both models retrained.'
    };
    sessionStorage.setItem('notice', messages[action]);
    location.reload();
  } catch (error) {
    showToast(error.message);
  } finally {
    if (action === 'import' || !sessionStorage.getItem('notice')) {
      button.innerHTML = original;
      button.disabled = false;
    }
  }
}));

if (one('#forecast')) {
  const {labels, units} = JSON.parse(one('#series').textContent);
  const ctx = one('#forecast').getContext('2d');
  const fill = ctx.createLinearGradient(0, 0, 0, 220);
  fill.addColorStop(0, '#4585ff45');
  fill.addColorStop(1, '#4585ff00');
  const base = {borderWidth: 2.6, tension: .35, cubicInterpolationMode: 'monotone', pointRadius: 0, pointHoverRadius: 5};
  const series = days => ({
    labels: labels.slice(0, 28 + days),
    datasets: [
      {...base, label: 'Ordered', data: units.slice(0, 28), borderColor: '#176b93', backgroundColor: fill, fill: true},
      {...base, label: 'Historical baseline', data: units.slice(0, 28 + days).map((n, i) => i < 27 ? null : n),
        borderColor: '#617985', borderDash: [6, 5]}
    ]
  });
  const ticks = {color: '#68788f', font: {family: 'Inter', size: 11}, maxRotation: 0, padding: 7};
  const chart = new Chart(ctx, {
    type: 'line', data: series(14),
    options: {
      animation: false, maintainAspectRatio: false, interaction: {intersect: false, mode: 'index'},
      plugins: {legend: {display: false}, tooltip: {cornerRadius: 12, padding: 12}},
      scales: {
        x: {ticks: {...ticks, maxTicksLimit: 6}, grid: {display: false}, border: {display: false}},
        y: {beginAtZero: true, border: {display: false, dash: [4, 4]}, grid: {color: '#e8edf4'},
          ticks: {...ticks, maxTicksLimit: 6, precision: 0}}
      }
    }
  });
  one('#period').onchange = event => {
    chart.data = series(Number(event.target.value));
    chart.update();
  };
}

const receipt = one('.receipt-form');
if (receipt) {
  const input = one('[name=quantity]', receipt);
  const updatePreview = () => {
    const units = input.valueAsNumber;
    const valid = Number.isInteger(units) && units > 0 && units <= Number(receipt.dataset.remaining);
    one('#new-stock').textContent = valid ? (Number(receipt.dataset.stock) + units).toLocaleString() : '—';
    one('#still-due').textContent = valid ? (Number(receipt.dataset.remaining) - units).toLocaleString() : '—';
  };
  input.addEventListener('input', updatePreview);
  updatePreview();
}
