const feed = document.querySelector("[data-news-layout]");
if (feed?.querySelector("[data-week-template]")) {
  const weeks = new Map([...feed.querySelectorAll('[data-week-template]')].map(template => [
    template.dataset.weekTemplate, template,
  ]));
  const latest = weeks.keys().next().value;
  const content = feed.querySelector('.demo-week-content');
  const title = feed.querySelector('#demo-feed-title');
  const date = feed.querySelector('#demo-date');
  const count = feed.querySelector('#demo-count');
  const back = feed.querySelector('.demo-latest');
  const alertLink = feed.querySelector('[data-update-view]');
  const alertMissing = feed.querySelector('[data-update-missing]');
  const archiveJump = feed.querySelector('.demo-archive-jump');
  const updates = JSON.parse(feed.dataset.updates || '{}');
  const empty = feed.querySelector('.demo-empty');
  const filter = feed.querySelector('.demo-filter');
  const filterValue = feed.querySelector('#demo-filter-value');
  const filterExtra = feed.querySelector('#demo-filter-extra');
  const checkboxes = [...filter.querySelectorAll('input[type="checkbox"]')];
  const links = [...feed.querySelectorAll('.demo-week-link')];
  let selected = new Set();
  let currentWeek;
  let transition;
  const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");

  function filterWeek() {
    let visible = 0;
    for (const row of content.querySelectorAll('li')) {
      row.hidden = selected.size > 0 && !selected.has(row.dataset.source);
      if (!row.hidden) visible++;
    }
    count.textContent = visible + (visible === 1 ? ' update' : ' updates');
    empty.hidden = visible > 0;
    const [firstSource] = selected;
    filterValue.textContent = firstSource ?? 'All Sources';
    filterValue.title = firstSource ?? '';
    filterExtra.hidden = selected.size < 2;
    filterExtra.textContent = selected.size > 1 ? `+${selected.size - 1}` : '';
  }

  function showWeek() {
    const params = new URLSearchParams(location.search);
    const key = params.get('week');
    const updateId = params.get('update');
    const alertIds = new Set(updateId && Object.hasOwn(updates, updateId) ? updates[updateId] : []);
    const alertRows = alertIds.size ? [...weeks.values()].flatMap(template =>
      [...template.content.querySelectorAll('[data-feed-id]')].filter(row => alertIds.has(row.dataset.feedId))
    ) : [];
    const alertActive = alertRows.length > 0;
    const active = alertActive ? `alert:${updateId}` : weeks.has(key) ? key : latest;
    alertMissing.hidden = !updateId || alertActive;
    alertLink.hidden = !alertActive;
    archiveJump.hidden = alertActive;
    filter.hidden = alertActive;
    date.hidden = alertActive;
    if (active === currentWeek) return;
    const initial = currentWeek === undefined;
    const animate = !initial && !reducedMotion.matches;
    currentWeek = active;
    transition?.cancel();
    if (alertActive) {
      const list = document.createElement('ul');
      list.className = 'news-list';
      list.setAttribute('role', 'list');
      list.append(...alertRows.map(row => row.cloneNode(true)));
      content.replaceChildren(list);
      selected.clear();
      checkboxes.forEach(input => { input.checked = false; });
    } else if (!initial || active !== latest) {
      content.replaceChildren(weeks.get(active).content.cloneNode(true));
    }
    if (animate) {
      transition = content.animate(
        [{ opacity: 0, transform: "translateY(8px)" }, { opacity: 1, transform: "translateY(0)" }],
        { duration: 260, easing: "ease-out" },
      );
    }
    title.textContent = alertActive ? 'Stories from this alert' : active === latest ? 'Latest updates' : 'Weekly updates';
    date.textContent = content.firstElementChild.dataset.label ?? '';
    back.hidden = alertActive || active === latest;
    for (const link of links) {
      if (link.dataset.weekLink === active) {
        link.setAttribute('aria-current', 'true');
        for (let parent = link.parentElement; parent; parent = parent.parentElement) {
          if (parent instanceof HTMLDetailsElement) parent.open = true;
        }
      } else {
        link.removeAttribute('aria-current');
      }
    }
    filterWeek();
  }

  feed.addEventListener('click', event => {
    if (!(event.target instanceof Element)) return;
    const link = event.target.closest('[data-week-link]');
    if (!link || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    const url = new URL(link.href);
    if (url.href !== location.href) history.pushState({}, '', url);
    showWeek();
    if (matchMedia('(max-width: 48rem)').matches) {
      title.focus({ preventScroll: true });
      title.scrollIntoView({ behavior: reducedMotion.matches ? "instant" : "smooth" });
    } else if (link === back) {
      title.focus({ preventScroll: true });
    }
  });
  window.addEventListener('popstate', showWeek);
  function openLinkedMonth() {
    const month = document.getElementById(location.hash.slice(1));
    if (month instanceof HTMLDetailsElement && feed.contains(month)) month.open = true;
  }
  window.addEventListener('hashchange', openLinkedMonth);
  openLinkedMonth();

  filter.querySelector('.demo-source-options').addEventListener('change', () => {
    selected = new Set(checkboxes.filter(input => input.checked).map(input => input.value));
    filterWeek();
  });
  function clearFilter() {
    selected.clear();
    checkboxes.forEach(input => { input.checked = false; });
    filterWeek();
  }
  filter.querySelector('.demo-clear').addEventListener('click', clearFilter);
  empty.querySelector('button').addEventListener('click', () => {
    clearFilter();
    filter.querySelector('summary').focus();
  });
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && filter.open) {
      filter.open = false;
      filter.querySelector('summary').focus();
    }
  });
  document.addEventListener('click', event => {
    if (filter.open && !filter.contains(event.target)) filter.open = false;
  });
  showWeek();
}
