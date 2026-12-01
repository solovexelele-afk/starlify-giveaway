'use strict';
const tg = window.Telegram?.WebApp;
const view = document.getElementById('view');
const blank = () => ({ channels: [], text: '', button: '', winners: '1', end: '1д', start: '', required: '', media: '', fileName: '',
  captcha: false, premium: false, boost: false, refs: false });
const S = { tab: 'joined', drop: null, data: null, captcha: null, form: blank() };

/* элементы строятся через textContent: чужой текст не станет разметкой */
function el(tag, props = {}, ...kids) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...kids.filter(Boolean));
  return node;
}
const text = (tag, value, cls = '') => el(tag, { className: cls, textContent: value });
const btn = (label, onclick, cls = 'btn') => el('button', { type: 'button', className: cls, textContent: label, onclick });
function toast(message) {
  const t = document.getElementById('toast');
  t.textContent = message; t.classList.add('show');
  clearTimeout(t.timer); t.timer = setTimeout(() => t.classList.remove('show'), 3500);
}
async function api(action, body = {}) {
  const r = await fetch(`/api/${action}`, { method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ...body, init: tg?.initData || '' }) });
  const j = await r.json();
  if (!r.ok) throw new Error(j.error || 'Не получилось');
  return j;
}
async function guard(button, work) {
  button.disabled = true;
  try { await work(); } catch (e) { toast(e.message); }
  button.disabled = false;
}
const confirmThen = (question, work) => tg?.showConfirm ? tg.showConfirm(question, ok => ok && work()) : confirm(question) && work();

const STATUS = { scheduled: 'запланирован', active: 'идёт', done: 'завершён', cancelled: 'отменён', failed: 'не опубликован', draft: 'готовится' };
function left(d) {
  if (d.status === 'scheduled') return `старт ${new Date(d.starts * 1000).toLocaleString('ru', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })}`;
  if (d.status !== 'active') return STATUS[d.status];
  if (!d.ends) return `до ${d.max} участников`;
  let s = Math.max(0, d.ends - Math.floor(Date.now() / 1000));
  if (!s) return 'подводим итоги';
  const days = Math.floor(s / 86400); s %= 86400;
  const clock = [Math.floor(s / 3600), Math.floor(s / 60) % 60, s % 60].map(n => String(n).padStart(2, '0')).join(':');
  return days ? `${days} д ${clock}` : clock;
}

async function open(id) { S.captcha = null; S.drop = await api('drop', { id }); render(); window.scrollTo(0, 0); }
function go(tab) { S.tab = tab; S.drop = null; render(); window.scrollTo(0, 0); }
async function reload() { S.data = await api('state'); render(); }

function listView(title, drops, empty) {
  return [text('h1', title), ...(drops.length ? drops.map(d => {
    const b = el('button', { type: 'button', className: 'item', onclick: () => guard(b, () => open(d.id)) },
      text('b', d.title), text('small', d.channel),
      el('span', { className: 'foot' }, text('span', d.won ? 'Вы выиграли' : left(d)), text('span', `участников: ${d.people}`)));
    return b;
  }) : [text('p', empty, 'muted')])];
}

function dropView(d) {
  const action = (label, name, question, cls = 'btn', extra = {}) => {
    const b = btn(label, () => confirmThen(question, () => guard(b, async () => {
      S.drop = await api(name, { id: d.id, ...extra }); await reload();
    })), cls);
    return b;
  };
  const enter = (button, name, extra = {}) => guard(button, async () => {
    const r = await api(name, { id: d.id, ...extra }); toast(r.message); S.drop = r.drop; S.captcha = r.captcha || null; await reload();
  });
  const join = d.status === 'active' && !S.captcha && btn(d.joined ? 'Вы участвуете' : d.button, () => enter(join, 'join'));
  if (join) join.disabled = d.joined;
  const captcha = S.captcha && !d.joined && el('div', {}, text('h2', `${S.captcha.question} = ?`),
    el('div', { className: 'chips' }, ...S.captcha.options.map(n => btn(String(n), e => enter(e.target, 'captcha', { answer: n }), ''))));
  const rules = d.conditions.length > 0 && el('div', {}, text('h2', 'Условия'),
    el('div', { className: 'list' }, ...d.conditions.map(c => el('div', { className: 'row' }, text('span', c)))));
  const invite = d.link && d.status === 'active' && el('div', {}, text('h2', `Ваших шансов: ${d.tickets}`),
    btn('Пригласить друга', () => tg?.openTelegramLink(`https://t.me/share/url?url=${encodeURIComponent(d.link)}`), 'btn second'));
  const proof = d.proof && btn('Проверить итоги', () => tg?.openLink ? tg.openLink(location.origin + d.proof) : location.assign(d.proof), 'btn second');
  const results = d.result && el('div', {}, text('h2', 'Победители'),
    d.result.length ? el('div', { className: 'list' }, ...d.result.map((w, i) => el('div', { className: 'row' },
      text('span', `${i + 1}. ${w.name}`), d.own && action('Заменить', 'reroll', `Заменить ${w.name}?`, '', { user: w.id }))))
      : text('p', 'Никто не выполнил условия.', 'muted'));
  const channels = d.required.length > 0 && el('div', {}, text('h2', 'Нужно подписаться'),
    el('div', { className: 'list' }, ...d.required.map(name => el('a', { className: 'row', href: `https://t.me/${name.slice(1)}`,
      onclick: e => { e.preventDefault(); tg?.openTelegramLink(`https://t.me/${name.slice(1)}`); } }, text('span', name), text('span', '›', 'muted')))));
  const clock = text('div', left(d), 'clock'); clock.id = 'clock';
  return [btn('‹ Назад', () => go(S.tab), 'back'), text('p', d.channel, 'muted'), text('h1', d.title),
    el('div', { className: 'ticket' }, clock, el('div', { className: 'stats' },
      el('span', {}, String(d.people), text('small', 'участников')), el('span', {}, String(d.winners), text('small', 'победителей')))),
    text('div', d.text, 'text'), rules, channels, results, proof, captcha, join, invite,
    d.won && text('p', 'Вы выиграли. Приз выдаёт организатор.', 'center'),
    d.own && d.status === 'active' && action('Подвести итоги сейчас', 'finish', 'Подвести итоги сейчас?', 'btn second'),
    d.own && ['active', 'scheduled'].includes(d.status) && action('Отменить розыгрыш', 'cancel', 'Отменить розыгрыш?', 'btn second')];
}

function createView() {
  const f = S.form, channels = S.data.channels;
  const head = text('h1', 'Новый розыгрыш');
  if (!channels.length) {
    return [head, text('p', 'Сначала добавьте бота в администраторы своего канала с правом публикации.', 'muted'),
      btn('Добавить в канал', () => tg?.openTelegramLink(`https://t.me/${S.data.bot}?startchannel&admin=post_messages+edit_messages`)),
      btn('Я добавил', e => guard(e.target, reload), 'btn second')];
  }
  if (!f.channels.length) f.channels = [channels[0].id];
  const field = (label, node, key) => { node.value = f[key]; node.oninput = () => { f[key] = node.value; }; return el('label', {}, label, node); };
  const chips = (label, items) => el('label', {}, label, el('div', { className: 'chips' }, ...items));
  const picks = chips('Каналы (до 5)', channels.map(c => btn(c.title, () => {
    f.channels = f.channels.includes(c.id) ? f.channels.filter(x => x !== c.id) : [...f.channels, c.id].slice(0, 5); render();
  }, f.channels.includes(c.id) ? 'on' : '')));
  const file = el('input', { type: 'file', accept: 'image/jpeg,image/png,image/webp,image/gif,video/mp4' });
  file.onchange = () => guard(file, async () => {
    const body = new FormData(); body.append('init', tg?.initData || ''); body.append('file', file.files[0]);
    toast('Загружаю…');
    const r = await fetch('/api/upload', { method: 'POST', body }); const j = await r.json();
    if (!r.ok) throw new Error(j.error || 'Не получилось');
    f.media = j.media; f.fileName = file.files[0].name; render();
  });
  const media = f.media ? el('label', {}, `Файл: ${f.fileName}`, btn('Убрать', () => { f.media = ''; render(); }, 'btn second'))
    : el('label', {}, 'Фото, видео или GIF (необязательно)', file);
  const ends = el('div', { className: 'chips' }, ...[['1 час', '1ч'], ['1 день', '1д'], ['3 дня', '3д'], ['7 дней', '7д']].map(([label, value]) =>
    btn(label, () => { f.end = value; render(); }, f.end === value ? 'on' : '')));
  const options = chips('Условия', [['captcha', 'Капча'], ['premium', 'Только Premium'], ['boost', 'Буст канала'], ['refs', 'Шансы за друзей']]
    .map(([key, label]) => btn(label, () => { f[key] = !f[key]; render(); }, f[key] ? 'on' : '')));
  const submit = btn(f.start ? 'Запланировать' : 'Опубликовать', () => confirmThen(f.start ? 'Запланировать розыгрыш?' : 'Опубликовать пост?', () => guard(submit, async () => {
    const r = await api('create', { ...f, starts: f.start ? Math.floor(new Date(f.start).getTime() / 1000) : 0 });
    S.form = blank(); toast('Готово'); S.tab = 'mine'; await reload(); await open(r.id);
  })));
  const startInput = field('Начать позже (пусто — сразу)', el('input', { type: 'datetime-local' }), 'start');
  startInput.onchange = render;
  return [head, picks, field('Текст поста: приз и условия', el('textarea', { rows: 6, maxLength: 3000, placeholder: 'Разыгрываем 3 NFT-подарка…' }), 'text'),
    media, field('Текст кнопки', el('input', { maxLength: 30, placeholder: 'Участвовать' }), 'button'),
    field('Победителей', el('input', { type: 'number', min: 1, max: 50, inputMode: 'numeric' }), 'winners'),
    field('Окончание: срок (2ч, 3д) или число участников (100)', el('input', { maxLength: 20 }), 'end'), ends, startInput,
    field('Ещё подписаться на (через пробел, необязательно)', el('input', { placeholder: '@channel', maxLength: 300 }), 'required'),
    options, submit];
}

function render() {
  const screen = S.drop ? dropView(S.drop)
    : S.tab === 'create' ? createView()
    : S.tab === 'mine' ? listView('Мои розыгрыши', S.data.mine, 'Вы ещё не создавали розыгрыши.')
    : listView('Участвую', S.data.joined, 'Нажмите «Участвовать» под постом розыгрыша, и он появится здесь.');
  view.replaceChildren(...screen.filter(Boolean));
  document.querySelectorAll('#tabs button').forEach(b => b.classList.toggle('on', b.dataset.tab === S.tab));
  if (S.drop) tg?.BackButton?.show(); else tg?.BackButton?.hide();
}

setInterval(() => { const c = document.getElementById('clock'); if (c && S.drop) c.textContent = left(S.drop); }, 1000);
document.querySelectorAll('#tabs button').forEach(b => b.onclick = () => { if (S.data) go(b.dataset.tab); });
tg?.ready(); tg?.expand();
tg?.setHeaderColor?.('#000000'); tg?.setBackgroundColor?.('#000000'); tg?.setBottomBarColor?.('#000000');
tg?.BackButton?.onClick(() => go(S.tab));
reload().catch(e => view.replaceChildren(text('p', e.message, 'muted center')));
