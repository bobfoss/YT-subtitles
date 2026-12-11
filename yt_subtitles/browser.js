(() => {
  'use strict';

  const browserApi = window.YTLibraryBrowserPlugins;
  if (
    !browserApi
    || browserApi.apiVersion !== 2
    || browserApi.features?.entityCards !== 1
    || browserApi.features?.searchResultPresentations !== 1
  ) return;

  const CUE_PAGE_SIZE = 100;
  const CUE_SCROLL_THRESHOLD = 220;

  function closedCaptionsIconHtml() {
    return `<svg class="subtitle-availability-icon" height="24" viewBox="0 0 24 24" width="24" focusable="false" aria-hidden="true"><path d="M21.20 3.01L21 3H3L2.79 3.01C2.30 3.06 1.84 3.29 1.51 3.65C1.18 4.02 .99 4.50 1 5V19L1.01 19.20C1.05 19.66 1.26 20.08 1.58 20.41C1.91 20.73 2.33 20.94 2.79 20.99L3 21H21L21.20 20.98C21.66 20.94 22.08 20.73 22.41 20.41C22.73 20.08 22.94 19.66 22.99 19.20L23 19V5C23.00 4.50 22.81 4.02 22.48 3.65C22.15 3.29 21.69 3.06 21.20 3.01ZM3 19V5H21V19H3ZM6.97 8.34C6.42 8.64 5.96 9.09 5.64 9.63L5.50 9.87C5.16 10.53 4.99 11.26 5 12L5.00 12.27C5.04 12.92 5.21 13.55 5.50 14.12L5.64 14.36C5.96 14.90 6.42 15.35 6.97 15.65L7.21 15.77C7.79 16.01 8.43 16.06 9.03 15.91L9.29 15.83C9.88 15.61 10.39 15.23 10.77 14.73C10.93 14.53 11.00 14.27 10.97 14.02C10.94 13.77 10.82 13.53 10.63 13.37C10.44 13.20 10.19 13.11 9.93 13.12C9.68 13.13 9.44 13.24 9.26 13.43L9.19 13.50C9.05 13.70 8.85 13.85 8.62 13.94L8.54 13.97C8.35 14.02 8.16 14.00 7.99 13.92L7.91 13.88C7.67 13.75 7.48 13.56 7.35 13.32L7.28 13.20C7.11 12.88 7.02 12.52 7.00 12.16L7 12C6.99 11.58 7.09 11.16 7.28 10.79L7.35 10.67C7.48 10.43 7.67 10.24 7.91 10.11C8.10 10.00 8.32 9.97 8.54 10.02L8.62 10.05C8.81 10.12 8.98 10.24 9.11 10.39L9.19 10.49L9.26 10.57C9.43 10.74 9.66 10.85 9.91 10.87C10.15 10.89 10.40 10.81 10.59 10.66C10.79 10.51 10.92 10.29 10.96 10.05C11.01 9.80 10.96 9.55 10.83 9.34L10.77 9.26L10.60 9.05C10.24 8.65 9.79 8.35 9.29 8.16L9.03 8.08C8.34 7.91 7.60 8.00 6.97 8.34ZM14.97 8.34C14.42 8.64 13.96 9.09 13.64 9.63L13.50 9.87C13.16 10.53 12.99 11.26 13 12L13.00 12.27C13.04 12.92 13.21 13.55 13.50 14.12L13.64 14.36C13.96 14.90 14.42 15.35 14.97 15.65L15.21 15.77C15.79 16.01 16.43 16.06 17.03 15.91L17.29 15.83C17.88 15.61 18.39 15.23 18.77 14.73C18.93 14.53 19.00 14.27 18.97 14.02C18.94 13.77 18.82 13.53 18.63 13.37C18.44 13.20 18.19 13.11 17.93 13.12C17.68 13.13 17.44 13.24 17.26 13.43L17.19 13.50C17.05 13.70 16.85 13.85 16.62 13.94L16.54 13.97C16.35 14.02 16.16 14.00 15.99 13.92L15.91 13.88C15.67 13.75 15.48 13.56 15.35 13.32L15.28 13.20C15.11 12.88 15.02 12.52 15.00 12.16L15 12C14.99 11.58 15.09 11.16 15.28 10.79L15.35 10.67C15.48 10.43 15.67 10.24 15.91 10.11C16.10 10.00 16.32 9.97 16.54 10.02L16.62 10.05C16.81 10.12 16.98 10.24 17.11 10.39L17.19 10.49L17.26 10.57C17.43 10.74 17.66 10.85 17.91 10.87C18.15 10.89 18.40 10.81 18.59 10.66C18.79 10.51 18.92 10.29 18.96 10.05C19.01 9.80 18.96 9.55 18.83 9.34L18.77 9.26L18.60 9.05C18.24 8.65 17.79 8.35 17.29 8.16L17.03 8.08C16.34 7.91 15.60 8.00 14.97 8.34Z" fill="white"></path></svg>`;
  }

  function subtitleAvailabilityElement() {
    const metadata = document.createElement('span');
    metadata.className = 'subtitle-availability';
    metadata.innerHTML = `${closedCaptionsIconHtml()}<span>Subtitles</span>`;
    return metadata;
  }

  function subtitleVideoId(entity) {
    if (entity?.kind === 'video') return String(entity.id || '');
    if (entity?.kind === 'clip') return String(entity.item?.source_video_id || '');
    return '';
  }

  async function prepareEntityCards(entities, host) {
    const videoIds = [...new Set(entities.map(subtitleVideoId).filter(Boolean))];
    const available = new Set();
    for (let start = 0; start < videoIds.length; start += 500) {
      const payload = await host.requestJson('videos', {
        id: videoIds.slice(start, start + 500),
      });
      for (const [videoId, state] of Object.entries(payload.videos || {})) {
        if (state?.hasSubtitles === true) available.add(videoId);
      }
    }
    return available;
  }

  function renderEntityCard(entity, available) {
    if (!available?.has(subtitleVideoId(entity))) return null;
    const metadata = subtitleAvailabilityElement();
    return entity.kind === 'video'
      ? { primaryMetadata: [metadata] }
      : { secondaryMetadata: [metadata] };
  }

  function timestampLabel(milliseconds) {
    const totalSeconds = Math.max(0, Math.floor(Number(milliseconds || 0) / 1000));
    const hours = Math.floor(totalSeconds / 3600);
    const minutes = Math.floor((totalSeconds % 3600) / 60);
    const seconds = totalSeconds % 60;
    return hours
      ? `${hours}:${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}`
      : `${minutes}:${String(seconds).padStart(2, '0')}`;
  }

  function watchUrl(videoId, startMs) {
    const seconds = Math.max(0, Math.floor(Number(startMs || 0) / 1000));
    return `https://www.youtube.com/watch?v=${encodeURIComponent(videoId)}&t=${seconds}s`;
  }

  function subtitleResultKey(result) {
    return result?.kind === 'clip'
      ? `clip:${String(result.id || '')}`
      : String(result?.id || '');
  }

  async function prepareSearchResultPresentation(results, host, { query = '' } = {}) {
    const matches = new Map();
    if (!query.trim()) return matches;
    const matchedResults = results.filter(
      result => (
        result?.pluginFacets?.subtitles === true
        && (result.pluginSearchMatches || []).includes('subtitles')
      )
    );
    const videoIds = [...new Set(
      matchedResults
        .filter(result => result?.kind === 'video')
        .map(result => result.id || '')
        .filter(Boolean)
    )];
    for (let start = 0; start < videoIds.length; start += 500) {
      const payload = await host.requestJson('matches', {
        q: query,
        id: videoIds.slice(start, start + 500),
      });
      for (const hit of payload.hits || []) {
        if (hit?.video_id) matches.set(String(hit.video_id), hit);
      }
    }
    const clipResults = matchedResults.filter(result => result?.kind === 'clip');
    for (let start = 0; start < clipResults.length; start += 500) {
      const batch = clipResults.slice(start, start + 500);
      const payload = await host.requestJson('clip-matches', {
        q: query,
        clip: batch.map(result => {
          const clip = result.item || {};
          return [clip.clip_id, clip.source_video_id, clip.start_ms, clip.end_ms]
            .map(value => String(value ?? ''))
            .join('|');
        }),
      });
      for (const hit of payload.hits || []) {
        if (hit?.clip_id) matches.set(`clip:${String(hit.clip_id)}`, hit);
      }
    }
    return matches;
  }

  function renderSearchResultPresentation(result, matches, host) {
    const match = matches?.get(subtitleResultKey(result));
    if (!match) return null;
    const summary = document.createElement('div');
    summary.className = 'description subtitle-hit-snippet';
    summary.dataset.subtitleSearchMatch = '';
    const highlighting = host.ui.searchHighlight;
    summary.innerHTML = highlighting.hitHtml ? highlighting.hitHtml(match) : host.ui.searchHighlight.snippetHtml(match.snippet);
    return { kindLabel: 'Subtitle', summary };
  }

  async function prepareSubtitleCards(items, host, options = {}) {
    if (options.sharedVideos) return;
    const videos = await host.libraryVideos(items.map(item => item.video_id));
    for (const item of items) item.video = videos.get(item.video_id);
  }

  function renderSubtitleCard(item, host) {
    const video = item.video || { video_id: item.video_id };
    const hit = subtitleContent(item, host);
    return host.ui.createSearchVideoCard(video, {
      resultKind: 'Subtitle',
      externalUrl: watchUrl(item.video_id, item.start_ms),
      descriptionHtml: hit.outerHTML,
    });
  }

  function subtitleContent(item, host) {
    const hit = cueRow(item.video_id, { ...item, startMs: item.start_ms }, host, true);
    hit.dataset.subtitleSearchMatch = '';
    return hit;
  }

  function distinctTranscriptTracks(tracks) {
    const seenPayloads = new Set();
    return tracks.filter(track => {
      const contentHash = String(track.content_sha256 || track.track_id || '');
      if (seenPayloads.has(contentHash)) return false;
      seenPayloads.add(contentHash);
      return true;
    });
  }

  function cueRow(videoId, cue, host, highlight = false) {
    const row = document.createElement('div');
    row.className = 'subtitle-cue';
    const timestamp = document.createElement('a');
    timestamp.className = 'subtitle-cue-time';
    timestamp.href = watchUrl(videoId, cue.startMs);
    timestamp.target = '_blank';
    timestamp.rel = 'noreferrer';
    timestamp.textContent = timestampLabel(cue.startMs);
    const text = document.createElement('span');
    text.className = 'subtitle-cue-text';
    if (highlight) {
      const highlighting = host.ui.searchHighlight;
      text.innerHTML = highlighting.hitHtml ? highlighting.hitHtml(cue) : host.ui.searchHighlight.snippetHtml(cue.snippet);
    } else {
      text.textContent = cue.text || '';
    }
    row.append(timestamp, text);
    return row;
  }

  function setTranscriptExpanded(panel, expanded) {
    const toggle = panel.querySelector('[data-subtitle-toggle]');
    const label = panel.querySelector('[data-subtitle-toggle-label]');
    const content = panel.querySelector('[data-subtitle-content]');
    if (toggle instanceof HTMLButtonElement) {
      toggle.setAttribute('aria-expanded', expanded ? 'true' : 'false');
    }
    if (label instanceof HTMLElement) {
      label.textContent = expanded ? 'Hide transcript' : 'Show transcript';
    }
    if (content instanceof HTMLElement) content.hidden = !expanded;
  }

  function resetCueView(panel) {
    const generation = Number(panel.dataset.subtitleLoadGeneration || 0) + 1;
    panel.dataset.subtitleLoadGeneration = String(generation);
    panel.dataset.subtitleLoading = 'false';
    panel.dataset.subtitleNextOffset = '0';
    panel.dataset.subtitleTotal = '';
    panel.querySelector('.subtitle-cues')?.replaceChildren();
    const status = panel.querySelector('.subtitle-cue-status');
    if (status instanceof HTMLElement) status.textContent = '';
    const loading = panel.querySelector('[data-subtitle-loading]');
    if (loading instanceof HTMLElement) loading.hidden = true;
    const scroll = panel.querySelector('[data-subtitle-scroll]');
    if (scroll instanceof HTMLElement) scroll.scrollTop = 0;
  }

  function loadNextCuePageIfNeeded(panel, host) {
    const scroll = panel.querySelector('[data-subtitle-scroll]');
    if (!(scroll instanceof HTMLElement)) return;
    if (panel.dataset.subtitleLoading === 'true') return;
    const nextOffset = Number(panel.dataset.subtitleNextOffset || 0);
    const total = Number(panel.dataset.subtitleTotal || 0);
    if (nextOffset >= total) return;
    const remaining = scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight;
    if (remaining < CUE_SCROLL_THRESHOLD) void loadCuePage(panel, host);
  }

  async function loadCuePage(panel, host) {
    const videoId = panel.dataset.subtitlePanel || '';
    const select = panel.querySelector('[data-subtitle-track]');
    const trackId = select?.value || panel.dataset.subtitleTrackId || '';
    const cues = panel.querySelector('.subtitle-cues');
    const status = panel.querySelector('.subtitle-cue-status');
    const loading = panel.querySelector('[data-subtitle-loading]');
    if (!videoId || !trackId || !(cues instanceof HTMLElement)) return;
    if (panel.dataset.subtitleLoading === 'true') return;
    const offset = Number(panel.dataset.subtitleNextOffset || 0);
    const knownTotal = panel.dataset.subtitleTotal;
    if (knownTotal !== '' && offset >= Number(knownTotal || 0)) return;
    const generation = Number(panel.dataset.subtitleLoadGeneration || 0);
    const searchQuery = String(panel.dataset.subtitleQuery || '').trim();
    panel.dataset.subtitleLoading = 'true';
    if (loading instanceof HTMLElement) loading.hidden = false;
    if (offset === 0 && status instanceof HTMLElement) {
      status.textContent = searchQuery ? 'Searching transcript...' : 'Loading transcript...';
    }
    try {
      const params = { limit: CUE_PAGE_SIZE, offset };
      if (panel.dataset.subtitleStartMs && panel.dataset.subtitleEndMs) {
        params.start_ms = panel.dataset.subtitleStartMs;
        params.end_ms = panel.dataset.subtitleEndMs;
      }
      const payload = await host.requestJson(
        `videos/${encodeURIComponent(videoId)}/tracks/${encodeURIComponent(trackId)}/${searchQuery ? 'search' : 'cues'}`,
        searchQuery ? { ...params, q: searchQuery } : params,
      );
      if (generation !== Number(panel.dataset.subtitleLoadGeneration || 0)) return;
      const items = searchQuery ? (payload.matches || []) : (payload.cues || []);
      if (offset === 0) cues.replaceChildren();
      const renderRows = (items, start, digest) => items.map((cue, i) => {
        const key = `${digest}:${start + i}`;
        const line = !searchQuery && panel.matchLines?.get(key);
        const row = cueRow(videoId, line ? {...cue, ...line} : cue, host, Boolean(searchQuery || line));
        row.dataset.cueTarget = key;
        return row;
      });
      cues.append(...renderRows(items, payload.offset, payload.contentSha256));
      if (panel.dataset.subtitleAnchor) {
        delete panel.dataset.subtitleAnchor;
        host.ui.offerEarlierRows(cues, payload.offset, CUE_PAGE_SIZE, async (earlier, limit) => {
          const page = await host.requestJson(`videos/${encodeURIComponent(videoId)}/tracks/${encodeURIComponent(trackId)}/cues`, {offset: earlier, limit});
          return renderRows(page.cues, page.offset, page.contentSha256);
        });
      }
      const loaded = Number(payload.offset || 0) + items.length;
      const total = Number(payload.total || loaded);
      panel.dataset.subtitleNextOffset = String(loaded);
      panel.dataset.subtitleTotal = String(total);
      if (status instanceof HTMLElement) {
        if (searchQuery && total === 0) {
          status.textContent = `No matches for “${searchQuery}”`;
        } else {
          const unit = searchQuery ? (total === 1 ? 'match' : 'matches') : 'cues';
          status.textContent = `${loaded.toLocaleString()} of ${total.toLocaleString()} ${unit}`;
        }
      }
      requestAnimationFrame(() => loadNextCuePageIfNeeded(panel, host));
    } catch (error) {
      if (generation !== Number(panel.dataset.subtitleLoadGeneration || 0)) return;
      if (status instanceof HTMLElement) {
        status.textContent = error instanceof Error ? error.message : String(error);
      }
    } finally {
      if (generation === Number(panel.dataset.subtitleLoadGeneration || 0)) {
        panel.dataset.subtitleLoading = 'false';
        if (loading instanceof HTMLElement) loading.hidden = true;
      }
    }
  }

  async function renderVideoPanel(videoId, host, options = {}) {
    if (!host.supports('video_subtitle_cues')) return null;
    const payload = await host.requestJson(`videos/${encodeURIComponent(videoId)}/tracks`);
    const tracks = distinctTranscriptTracks(payload.tracks || []);
    if (!tracks.length) return null;
    const escapeHtml = host.ui.escapeHtml;
    const panel = document.createElement('article');
    panel.className = 'card subtitle-panel';
    panel.dataset.subtitlePanel = videoId;
    panel.dataset.subtitleTrackId = String(tracks[0].track_id);
    panel.subtitleTracks = tracks;
    if (options.startMs !== undefined && options.endMs !== undefined) {
      panel.dataset.subtitleStartMs = String(options.startMs);
      panel.dataset.subtitleEndMs = String(options.endMs);
    }
    const panelId = String(options.panelId || videoId);
    const contentId = `subtitle-content-${panelId.replace(/[^A-Za-z0-9_-]/g, '-')}`;
    const controls = tracks.length > 1
      ? `<label>Track <select data-subtitle-track>${tracks.map(track => (
          `<option value="${Number(track.track_id)}">${escapeHtml(track.display_label)}</option>`
        )).join('')}</select></label>`
      : `<span>${escapeHtml(tracks[0].display_label)}</span>`;
    panel.innerHTML = `
      <div class="subtitle-panel-heading">
        <div>
          <div class="result-kind">Subtitles</div>
          <h3>Transcript</h3>
        </div>
        <div class="subtitle-panel-controls">
          ${controls}
          <button type="button" class="subtitle-transcript-toggle" data-subtitle-toggle aria-expanded="false" aria-controls="${escapeHtml(contentId)}">
            <span data-subtitle-toggle-label>Show transcript</span>
            <svg class="subtitle-toggle-chevron" viewBox="0 0 24 24" aria-hidden="true">
              <path d="M9 18l6-6-6-6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"></path>
            </svg>
          </button>
        </div>
      </div>
      <div id="${escapeHtml(contentId)}" data-subtitle-content hidden>
        <form class="subtitle-transcript-search" data-subtitle-search role="search">
          <input type="search" data-subtitle-search-input aria-label="Search transcript" placeholder="Search transcript" autocomplete="off">
          <button type="submit">Search</button>
          <button type="button" data-subtitle-search-clear hidden>Clear</button>
        </form>
        <div class="subtitle-cue-status" aria-live="polite"></div>
        <div class="subtitle-cue-scroll" data-subtitle-scroll role="region" aria-label="Transcript cues" tabindex="0">
          <div class="subtitle-cues"></div>
          <div class="subtitle-cue-loading" data-subtitle-loading hidden>Loading…</div>
        </div>
      </div>
    `;
    const transcriptScroll = panel.querySelector('[data-subtitle-scroll]');
    transcriptScroll?.addEventListener('scroll', () => {
      loadNextCuePageIfNeeded(panel, host);
    });
    panel.addEventListener('submit', event => {
      const form = event.target.closest('[data-subtitle-search]');
      if (!(form instanceof HTMLFormElement)) return;
      event.preventDefault();
      const input = form.querySelector('[data-subtitle-search-input]');
      const query = input instanceof HTMLInputElement ? input.value.trim() : '';
      if (input instanceof HTMLInputElement) input.value = query;
      panel.dataset.subtitleQuery = query;
      const clear = form.querySelector('[data-subtitle-search-clear]');
      if (clear instanceof HTMLButtonElement) clear.hidden = !query;
      resetCueView(panel);
      void loadCuePage(panel, host);
    });
    panel.addEventListener('input', event => {
      const input = event.target.closest('[data-subtitle-search-input]');
      if (!(input instanceof HTMLInputElement)) return;
      const clear = panel.querySelector('[data-subtitle-search-clear]');
      if (clear instanceof HTMLButtonElement) clear.hidden = !input.value;
      if (!input.value && panel.dataset.subtitleQuery) {
        panel.dataset.subtitleQuery = '';
        resetCueView(panel);
        void loadCuePage(panel, host);
      }
    });
    panel.addEventListener('click', event => {
      const clear = event.target.closest('[data-subtitle-search-clear]');
      if (clear instanceof HTMLButtonElement) {
        const input = panel.querySelector('[data-subtitle-search-input]');
        if (input instanceof HTMLInputElement) input.value = '';
        clear.hidden = true;
        panel.dataset.subtitleQuery = '';
        resetCueView(panel);
        void loadCuePage(panel, host);
        return;
      }
      const toggle = event.target.closest('[data-subtitle-toggle]');
      if (toggle instanceof HTMLButtonElement) {
        const expanded = toggle.getAttribute('aria-expanded') === 'true';
        setTranscriptExpanded(panel, !expanded);
        if (!expanded && !panel.querySelector('.subtitle-cue')) {
          resetCueView(panel);
          void loadCuePage(panel, host);
        }
        return;
      }
    });
    panel.addEventListener('change', event => {
      const select = event.target.closest('[data-subtitle-track]');
      if (!(select instanceof HTMLSelectElement)) return;
      panel.dataset.subtitleTrackId = select.value;
      if (panel.matchLines && !panel.dataset.subtitleQuery && panel.querySelector('[data-subtitle-toggle]').getAttribute('aria-expanded') === 'true') {
        void revealTrackMatch(panel, host).then(row => row?.scrollIntoView({block: 'nearest'}));
        return;
      }
      resetCueView(panel);
      const toggle = panel.querySelector('[data-subtitle-toggle]');
      if (
        toggle instanceof HTMLButtonElement
        && toggle.getAttribute('aria-expanded') === 'true'
      ) {
        void loadCuePage(panel, host);
      }
    });
    return panel;
  }

  async function revealTrackMatch(panel, host, exact = '') {
    const track = panel.subtitleTracks.find(t => String(t.track_id) === panel.dataset.subtitleTrackId);
    if (!track) return;
    const prefix = track.content_sha256 + ':';
    const key = exact || [...panel.matchLines.keys()].find(value => value.startsWith(prefix));
    resetCueView(panel);
    delete panel.dataset.subtitleAnchor;
    if (key) {
      panel.dataset.subtitleAnchor = key;
      panel.dataset.subtitleNextOffset = String(Math.max(0, Number(key.slice(prefix.length)) - CUE_PAGE_SIZE / 2));
    }
    await loadCuePage(panel, host);
    if (panel.dataset.subtitleTrackId !== String(track.track_id)) return;
    if (key) return panel.querySelector(`[data-cue-target="${CSS.escape(key)}"]`);
    const status = panel.querySelector('.subtitle-cue-status');
    status.textContent = 'No matches in this track. ';
    const other = panel.subtitleTracks.find(t => [...panel.matchLines.keys()].some(value => value.startsWith(t.content_sha256 + ':')));
    if (other) {
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = `Show matches in ${other.display_label}`;
      button.onclick = () => {
        const select = panel.querySelector('[data-subtitle-track]');
        select.value = String(other.track_id);
        select.dispatchEvent(new Event('change', {bubbles: true}));
      };
      status.append(button);
    }
  }

  async function renderClipPanel(clip, host) {
    const videoId = String(clip?.source_video_id || '');
    const clipId = String(clip?.clip_id || '');
    const startMs = Number(clip?.start_ms);
    const endMs = Number(clip?.end_ms);
    if (!videoId || !clipId || !Number.isFinite(startMs) || !Number.isFinite(endMs)) {
      return null;
    }
    if (startMs < 0 || endMs <= startMs) return null;
    return renderVideoPanel(videoId, host, { panelId: clipId, startMs, endMs });
  }

  browserApi.register({
    id: 'subtitles',
    entityCards: {
      capability: 'video_subtitle_availability',
      kinds: ['video', 'clip'],
      prepare: prepareEntityCards,
      render: renderEntityCard,
    },
    search: {
      capability: 'subtitle_search',
      catalogCount: status => Number(status?.pluginStatus?.database?.mediaCount || 0),
      label: 'Subtitles',
      channelResults: true,
      prepareResults: prepareSubtitleCards,
      renderResult: renderSubtitleCard,
      renderContent: subtitleContent,
      resultKind: 'Subtitle',
      resultPresentation: {
        kinds: ['video', 'clip'],
        prepare: prepareSearchResultPresentation,
        render: renderSearchResultPresentation,
      },
      searchField: {
        key: 'subtitles',
        label: 'Subtitles',
        defaultEnabled: true,
        homeDefaultEnabled: false,
        appliesToKinds: ['videos', 'clips'],
      },
      preset: {
        id: 'subtitled',
        label: 'Subtitled',
        section: 'videos',
        sort: 'newest',
        preserveQuery: true,
        emptyMessage: ({ query }) => query
          ? 'No subtitle matches.'
          : 'No videos with subtitles.',
      },
      videoFacet: {
        presentLabel: 'subtitles',
        absentLabel: 'no subtitles',
        presentHashParam: 'with-subtitles',
        absentHashParam: 'without-subtitles',
      },
      clipFacet: {
        presentLabel: 'subtitles',
        absentLabel: 'no subtitles',
        presentHashParam: 'clips-with-subtitles',
        absentHashParam: 'clips-without-subtitles',
      },
    },
    videoDetail: {
      async revealMatch(panel, context, host) {
        setTranscriptExpanded(panel, true);
        panel.matchLines = new Map(context.lines.map(line => [line.target, line]));
        const exact = panel.matchLines.has(context.target) ? context.target : '';
        const track = exact && panel.subtitleTracks.find(t => exact.startsWith(t.content_sha256 + ':'));
        if (track) {
          const select = panel.querySelector('[data-subtitle-track]');
          if (select) select.value = String(track.track_id);
          panel.dataset.subtitleTrackId = String(track.track_id);
        }
        return revealTrackMatch(panel, host, exact);
      },
      capability: 'video_subtitle_tracks',
      render: renderVideoPanel,
    },
    clipDetail: {
      capability: 'video_subtitle_tracks',
      render: renderClipPanel,
    },
  });
})();
