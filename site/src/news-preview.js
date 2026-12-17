const preview = document.querySelector("[data-news-preview]");
if (preview?.querySelector("[data-week-template]")) {
  const weeks = new Map([...preview.querySelectorAll('[data-week-template]')].map(template => [
    template.dataset.weekTemplate, template,
  ]));
  const latest = weeks.keys().next().value;
  const content = preview.querySelector('.demo-week-content');
  const title = preview.querySelector('#demo-feed-title');
  const date = preview.querySelector('#demo-date');
  const count = preview.querySelector('#demo-count');
  const back = preview.querySelector('.demo-latest');
  const empty = preview.querySelector('.demo-empty');
  const filter = preview.querySelector('.demo-filter');
  const filterValue = preview.querySelector('#demo-filter-value');
  const filterExtra = preview.querySelector('#demo-filter-extra');
  const checkboxes = [...filter.querySelectorAll('input[type="checkbox"]')];
  const links = [...preview.querySelectorAll('.demo-week-link')];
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
    const key = new URL(location.href).searchParams.get('week');
    const active = weeks.has(key) ? key : latest;
    if (active === currentWeek) return;
    const animate = currentWeek !== undefined && !reducedMotion.matches;
    currentWeek = active;
    transition?.cancel();
    content.replaceChildren(weeks.get(active).content.cloneNode(true));
    if (animate) {
      transition = content.animate(
        [{ opacity: 0, transform: "translateY(8px)" }, { opacity: 1, transform: "translateY(0)" }],
        { duration: 260, easing: "ease-out" },
      );
    }
    title.textContent = active === latest ? 'Latest updates' : 'Weekly updates';
    date.textContent = content.firstElementChild.dataset.label;
    back.hidden = active === latest;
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

  preview.addEventListener('click', event => {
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
