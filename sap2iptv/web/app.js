const statusLine = document.querySelector('#status');
const count = document.querySelector('#count');
const filter = document.querySelector('#filter');
const empty = document.querySelector('#empty');
const list = document.querySelector('#channels');
let channels = [];
let loaded = false;

function render() {
  const query = filter.value.trim().toLocaleLowerCase('sk');
  const matches = channels.filter(channel => channel.name.toLocaleLowerCase('sk').includes(query));
  count.textContent = loaded ? String(channels.length) : '';
  empty.hidden = matches.length > 0;
  empty.textContent = !loaded ? 'Kanály sa nepodarilo načítať.'
    : query ? 'Žiadny kanál nezodpovedá vyhľadávaniu.'
      : 'Katalóg zatiaľ neobsahuje dostupné kanály.';
  list.replaceChildren(...matches.map(channel => {
    const row = document.createElement('li');
    const label = document.createElement('div');
    const title = document.createElement('strong');
    title.textContent = channel.name;
    const details = document.createElement('small');
    details.textContent = [channel.protocol.toUpperCase(), channel.source ? 'SSM' : 'ASM',
      channel.group + ':' + channel.port, channel.source].filter(Boolean).join(' · ');
    label.append(title, details);
    const link = document.createElement('a');
    link.href = channel.url;
    link.textContent = 'Stream';
    link.setAttribute('aria-label', 'Stream ' + channel.name);
    row.append(label, link);
    return row;
  }));
}

async function get(path) {
  const response = await fetch(path, {signal: AbortSignal.timeout(5000)});
  if (!response.ok) throw new Error(response.status);
  return response.json();
}

async function refresh() {
  try {
    const [data, stats] = await Promise.all([get('/api/channels'), get('/api/stats')]);
    channels = data.channels;
    loaded = true;
    const streaming = stats.active_streams + '/' + stats.max_streams + ' streamov';
    const health = stats.health.ok ? 'Služba dostupná' : 'Služba má obmedzenú prevádzku';
    statusLine.textContent = health + ' · ' + streaming;
  } catch {
    statusLine.textContent = 'Stav služby sa nepodarilo načítať.';
  }
  render();
  setTimeout(refresh, 10000);
}

filter.addEventListener('input', render);
refresh();
