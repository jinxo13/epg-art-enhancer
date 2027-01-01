// The artwork page's TMDB dialog: search TMDB for a title and choose the show or movie to take its pictures from.
'use strict';

const OVERVIEW_CHARACTERS = 240;

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text) {
    node.textContent = text;
  }
  if (className) {
    node.className = className;
  }
  return node;
}

function shorten(text) {
  if (text.length <= OVERVIEW_CHARACTERS) {
    return text;
  }
  const cut = text.slice(0, OVERVIEW_CHARACTERS);
  return cut.slice(0, cut.lastIndexOf(' ')) + '…';
}

function minutes(shortest, longest) {
  return shortest && shortest !== longest ? `${shortest}–${longest} min` : `${longest} min`;
}

// What the guide says of the title, to compare the results with: show or movie, how long it is on for, and its listings
function guideSays(guide) {
  const kind = guide.media === 'tv' ? 'Show' : guide.media === 'movie' ? 'Probably a movie' : 'Show or movie: not clear';
  const facts = [kind, guide.genre, guide.longest ? 'on for ' + minutes(guide.shortest, guide.longest) : '',
    guide.times === 1 ? 'listed once' : `listed ${guide.times} times`].filter(Boolean);
  const nodes = [element('strong', 'Your guide says'), ' ', element('small', facts.join(' · '))];
  for (const item of guide.listings) {
    const about = [item.episode, item.subtitle, item.year, item.channel, item.minutes ? `${item.minutes} min` : '']
      .filter(Boolean).join(' · ');
    const line = element('p');
    line.append(element('small', about), element('br'), item.description || 'No description');
    nodes.push(line);
  }
  return nodes;
}

function lengthText(media, length) {
  const seasons = length.seasons ? `${length.seasons} season${length.seasons === 1 ? '' : 's'}` : '';
  const time = length.minutes ? `${length.minutes} min${media === 'tv' ? ' an episode' : ''}` : '';
  return [seasons, time].filter(Boolean).map(part => ' · ' + part).join('');
}

function hidden(name, value) {
  const input = element('input');
  input.type = 'hidden';
  input.name = name;
  input.value = value;
  return input;
}

// One search result: poster, name, year, kind, the start of its description and a button to use it
function resultItem(item, title, current, view) {
  const li = element('li', '', item.tmdb === current ? 'chosen' : '');
  const picture = element('img');
  picture.alt = '';
  if (item.thumbnail) {
    picture.src = item.thumbnail;
  }
  li.append(picture);

  const about = element('div');
  const heading = element('strong', item.name + (item.year ? ` (${item.year})` : ''));
  const facts = element('small', `${item.media === 'tv' ? 'Show' : 'Movie'} · ${item.match}% match`);
  facts.dataset.tmdb = item.tmdb;  // its length is added once it is known
  facts.dataset.media = item.media;
  about.append(heading, ' ', facts);
  if (item.original && item.original.toLowerCase() !== item.name.toLowerCase()) {
    about.append(element('p', item.original));
  }
  if (item.overview) {
    about.append(element('p', shorten(item.overview)));
  }
  const link = element('a', 'View on TMDB');
  link.href = 'https://www.themoviedb.org/' + item.tmdb;
  link.target = '_blank';
  link.rel = 'noopener noreferrer';
  about.append(link);
  li.append(about);

  if (item.tmdb === current) {
    li.append(element('b', 'In use'));
  } else {
    const form = element('form');
    form.method = 'post';
    form.action = '/artwork';
    form.append(hidden('title', title), hidden('reference', item.tmdb), hidden('view', view));
    const use = element('button', 'Use this');
    use.name = 'action';
    use.value = 'set';
    form.append(use);
    li.append(form);
  }
  return li;
}

function setUp() {
  const dialog = document.getElementById('pick');
  const search = document.getElementById('search');
  const status = document.getElementById('status');
  const results = document.getElementById('results');
  const footer = dialog.querySelector('form.footer');
  const view = footer.elements.view.value;
  const guide = document.getElementById('guide-says');
  let chosen = { title: '', tmdb: '' };
  let searches = 0;

  // Each length takes TMDB a request, so the results are shown without waiting for them
  async function addLengths(items) {
    try {
      const response = await fetch('/artwork/lengths.json?' + new URLSearchParams({ tmdb: items.map(i => i.tmdb).join() }));
      const lengths = response.ok ? await response.json() : {};
      for (const facts of results.querySelectorAll('small[data-tmdb]')) {
        const length = lengths[facts.dataset.tmdb];
        if (length && !facts.dataset.done) {
          facts.dataset.done = 'yes';
          facts.append(lengthText(facts.dataset.media, length));
        }
      }
    } catch {
      // the results can be chosen from without them
    }
  }

  async function find(query) {
    const search = ++searches;
    results.replaceChildren();
    status.textContent = 'Searching…';
    try {
      const response = await fetch('/artwork/search.json?' + new URLSearchParams({ q: query, title: chosen.title }));
      const answer = await response.json();
      if (search !== searches) {
        return;  // another search was started meanwhile
      }
      if (!response.ok) {
        status.textContent = answer.error || 'TMDB did not answer.';
        return;
      }
      status.textContent = answer.results.length ? '' : 'Nothing found. Try other words, such as a shorter title.';
      guide.hidden = !answer.guide;
      guide.replaceChildren(...(answer.guide ? guideSays(answer.guide) : []));
      results.append(...answer.results.map(item => resultItem(item, chosen.title, chosen.tmdb, view)));
      if (answer.results.length) {
        addLengths(answer.results);
      }
    } catch {
      status.textContent = 'The search failed. Try again.';
    }
  }

  for (const button of document.querySelectorAll('button.pick')) {
    button.addEventListener('click', () => {
      chosen = { title: button.dataset.title, tmdb: button.dataset.tmdb };
      document.getElementById('pick-heading').textContent = 'Search TMDB: ' + chosen.title;
      footer.elements.title.value = chosen.title;
      document.getElementById('automatic').hidden = !button.dataset.chosen;
      search.elements.q.value = chosen.title;
      guide.hidden = true;  // until this title's is known
      dialog.showModal();
      find(chosen.title);
    });
  }
  search.addEventListener('submit', event => {
    event.preventDefault();
    find(search.elements.q.value);
  });
  document.getElementById('close').addEventListener('click', () => dialog.close());
}

document.addEventListener('DOMContentLoaded', setUp);
