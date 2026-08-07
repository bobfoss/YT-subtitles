(() => {
  'use strict';

  const browserApi = window.YTLibraryBrowserPlugins;
  if (!browserApi || browserApi.apiVersion !== 1) return;
  const videosWithSubtitles = new WeakSet();
  const subtitleMatches = new WeakMap();

  function closedCaptionsIconHtml() {
    return `<svg class="subtitle-availability-icon" height="24" viewBox="0 0 24 24" width="24" focusable="false" aria-hidden="true"><path d="M21.20 3.01L21 3H3L2.79 3.01C2.30 3.06 1.84 3.29 1.51 3.65C1.18 4.02 .99 4.50 1 5V19L1.01 19.20C1.05 19.66 1.26 20.08 1.58 20.41C1.91 20.73 2.33 20.94 2.79 20.99L3 21H21L21.20 20.98C21.66 20.94 22.08 20.73 22.41 20.41C22.73 20.08 22.94 19.66 22.99 19.20L23 19V5C23.00 4.50 22.81 4.02 22.48 3.65C22.15 3.29 21.69 3.06 21.20 3.01ZM3 19V5H21V19H3ZM6.97 8.34C6.42 8.64 5.96 9.09 5.64 9.63L5.50 9.87C5.16 10.53 4.99 11.26 5 12L5.00 12.27C5.04 12.92 5.21 13.55 5.50 14.12L5.64 14.36C5.96 14.90 6.42 15.35 6.97 15.65L7.21 15.77C7.79 16.01 8.43 16.06 9.03 15.91L9.29 15.83C9.88 15.61 10.39 15.23 10.77 14.73C10.93 14.53 11.00 14.27 10.97 14.02C10.94 13.77 10.82 13.53 10.63 13.37C10.44 13.20 10.19 13.11 9.93 13.12C9.68 13.13 9.44 13.24 9.26 13.43L9.19 13.50C9.05 13.70 8.85 13.85 8.62 13.94L8.54 13.97C8.35 14.02 8.16 14.00 7.99 13.92L7.91 13.88C7.67 13.75 7.48 13.56 7.35 13.32L7.28 13.20C7.11 12.88 7.02 12.52 7.00 12.16L7 12C6.99 11.58 7.09 11.16 7.28 10.79L7.35 10.67C7.48 10.43 7.67 10.24 7.91 10.11C8.10 10.00 8.32 9.97 8.54 10.02L8.62 10.05C8.81 10.12 8.98 10.24 9.11 10.39L9.19 10.49L9.26 10.57C9.43 10.74 9.66 10.85 9.91 10.87C10.15 10.89 10.40 10.81 10.59 10.66C10.79 10.51 10.92 10.29 10.96 10.05C11.01 9.80 10.96 9.55 10.83 9.34L10.77 9.26L10.60 9.05C10.24 8.65 9.79 8.35 9.29 8.16L9.03 8.08C8.34 7.91 7.60 8.00 6.97 8.34ZM14.97 8.34C14.42 8.64 13.96 9.09 13.64 9.63L13.50 9.87C13.16 10.53 12.99 11.26 13 12L13.00 12.27C13.04 12.92 13.21 13.55 13.50 14.12L13.64 14.36C13.96 14.90 14.42 15.35 14.97 15.65L15.21 15.77C15.79 16.01 16.43 16.06 17.03 15.91L17.29 15.83C17.88 15.61 18.39 15.23 18.77 14.73C18.93 14.53 19.00 14.27 18.97 14.02C18.94 13.77 18.82 13.53 18.63 13.37C18.44 13.20 18.19 13.11 17.93 13.12C17.68 13.13 17.44 13.24 17.26 13.43L17.19 13.50C17.05 13.70 16.85 13.85 16.62 13.94L16.54 13.97C16.35 14.02 16.16 14.00 15.99 13.92L15.91 13.88C15.67 13.75 15.48 13.56 15.35 13.32L15.28 13.20C15.11 12.88 15.02 12.52 15.00 12.16L15 12C14.99 11.58 15.09 11.16 15.28 10.79L15.35 10.67C15.48 10.43 15.67 10.24 15.91 10.11C16.10 10.00 16.32 9.97 16.54 10.02L16.62 10.05C16.81 10.12 16.98 10.24 17.11 10.39L17.19 10.49L17.26 10.57C17.43 10.74 17.66 10.85 17.91 10.87C18.15 10.89 18.40 10.81 18.59 10.66C18.79 10.51 18.92 10.29 18.96 10.05C19.01 9.80 18.96 9.55 18.83 9.34L18.77 9.26L18.60 9.05C18.24 8.65 17.79 8.35 17.29 8.16L17.03 8.08C16.34 7.91 15.60 8.00 14.97 8.34Z" fill="white"></path></svg>`;
  }

  function decorateSubtitleAvailability(card) {
    if (!(card instanceof HTMLElement) || card.querySelector('.subtitle-availability')) return;
    let host = card.querySelector('.video-availability');
    if (!(host instanceof HTMLElement)) {
      host = card.querySelector('.members-only-badge')?.parentElement || null;
    }
    if (!(host instanceof HTMLElement)) {
      const body = card.querySelector('.body');
      if (!(body instanceof HTMLElement)) return;
      host = document.createElement('div');
      host.className = 'video-availability';
      body.append(host);
    }
    host.classList.add('subtitle-availability-host');
    const decoration = document.createElement('span');
    decoration.className = 'subtitle-availability';
    decoration.innerHTML = `${closedCaptionsIconHtml()}<span>Subtitles</span>`;
    host.append(decoration);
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

  async function decorateCoreResults(results, host, { query = '' } = {}) {
    const subtitleResults = results.filter(
      result => result?.pluginFacets?.subtitles === true
    );
    for (const result of subtitleResults) {
      const video = result?.item;
      if (video?.video_id) videosWithSubtitles.add(video);
    }
    if (!query.trim()) return;
    const matchedResults = subtitleResults.filter(
      result => (result.pluginSearchMatches || []).includes('subtitles')
    );
    const videoIds = [...new Set(
      matchedResults
        .filter(result => result?.kind === 'video')
        .map(result => result?.item?.video_id || '')
        .filter(Boolean)
    )];
    const matches = new Map();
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
    for (const result of results) {
      const video = result?.item;
      const key = result?.kind === 'clip'
        ? `clip:${String(video?.clip_id || '')}`
        : String(video?.video_id || '');
      const match = video ? matches.get(key) : null;
      if (match) subtitleMatches.set(video, match);
    }
  }

  function decorateCoreResultCard(card, result, host) {
    const video = result?.item;
    if (videosWithSubtitles.has(video)) decorateSubtitleAvailability(card);
    const match = subtitleMatches.get(video);
    if (!match) return;
    const resultKind = card.querySelector('.result-kind');
    if (resultKind instanceof HTMLElement) resultKind.textContent = 'Subtitle';
    let snippet = card.querySelector('.description');
    if (!(snippet instanceof HTMLElement)) {
      const body = card.querySelector('.body');
      if (!(body instanceof HTMLElement)) return;
      snippet = document.createElement('div');
      snippet.className = 'description';
      body.append(snippet);
    }
    snippet.classList.add('subtitle-hit-snippet');
    snippet.innerHTML = host.ui.searchHighlight.snippetHtml(String(match.snippet || ''));
  }

  function preferredTracks(tracks) {
    const preferred = tracks.filter(track => Number(track.is_preferred || 0) === 1);
    const candidates = preferred.length ? preferred : tracks;
    const seenPayloads = new Set();
    return candidates.filter(track => {
      const contentHash = String(track.content_sha256 || track.track_id || '');
      if (seenPayloads.has(contentHash)) return false;
      seenPayloads.add(contentHash);
      return true;
    });
  }

  function trackLabel(track) {
    const language = track.language_name || track.language_tag || 'Unknown language';
    const kind = track.track_kind && track.track_kind !== 'unknown'
      ? ` · ${track.track_kind}`
      : '';
    return `${language}${kind}`;
  }

  function cueRow(videoId, cue) {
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
    text.textContent = cue.text || '';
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

  async function loadCuePage(panel, host, append) {
    const videoId = panel.dataset.subtitlePanel || '';
    const select = panel.querySelector('[data-subtitle-track]');
    const trackId = select?.value || panel.dataset.subtitleTrackId || '';
    const cues = panel.querySelector('.subtitle-cues');
    const status = panel.querySelector('.subtitle-cue-status');
    const button = panel.querySelector('[data-subtitle-more]');
    if (!videoId || !trackId || !(cues instanceof HTMLElement)) return;
    const offset = append ? Number(panel.dataset.subtitleNextOffset || 0) : 0;
    if (button instanceof HTMLButtonElement) button.disabled = true;
    if (status instanceof HTMLElement) status.textContent = 'Loading transcript...';
    try {
      const params = { limit: 250, offset };
      if (panel.dataset.subtitleStartMs && panel.dataset.subtitleEndMs) {
        params.start_ms = panel.dataset.subtitleStartMs;
        params.end_ms = panel.dataset.subtitleEndMs;
      }
      const payload = await host.requestJson(
        `videos/${encodeURIComponent(videoId)}/tracks/${encodeURIComponent(trackId)}/cues`,
        params,
      );
      if (!append) cues.replaceChildren();
      cues.append(...(payload.cues || []).map(cue => cueRow(videoId, cue)));
      const loaded = Number(payload.offset || 0) + (payload.cues || []).length;
      const total = Number(payload.total || loaded);
      panel.dataset.subtitleNextOffset = String(loaded);
      if (status instanceof HTMLElement) {
        status.textContent = `${loaded.toLocaleString()} of ${total.toLocaleString()} cues`;
      }
      if (button instanceof HTMLButtonElement) {
        button.hidden = loaded >= total;
      }
    } catch (error) {
      if (status instanceof HTMLElement) {
        status.textContent = error instanceof Error ? error.message : String(error);
      }
    } finally {
      if (button instanceof HTMLButtonElement) button.disabled = false;
    }
  }

  async function renderVideoPanel(videoId, host, options = {}) {
    if (!host.supports('video_subtitle_cues')) return null;
    const payload = await host.requestJson(`videos/${encodeURIComponent(videoId)}/tracks`);
    const tracks = preferredTracks(payload.tracks || []);
    if (!tracks.length) return null;
    const escapeHtml = host.ui.escapeHtml;
    const panel = document.createElement('article');
    panel.className = 'card subtitle-panel';
    panel.dataset.subtitlePanel = videoId;
    panel.dataset.subtitleTrackId = String(tracks[0].track_id);
    if (options.startMs !== undefined && options.endMs !== undefined) {
      panel.dataset.subtitleStartMs = String(options.startMs);
      panel.dataset.subtitleEndMs = String(options.endMs);
    }
    const panelId = String(options.panelId || videoId);
    const contentId = `subtitle-content-${panelId.replace(/[^A-Za-z0-9_-]/g, '-')}`;
    const controls = tracks.length > 1
      ? `<label>Track <select data-subtitle-track>${tracks.map(track => (
          `<option value="${Number(track.track_id)}">${escapeHtml(trackLabel(track))}</option>`
        )).join('')}</select></label>`
      : `<span>${escapeHtml(trackLabel(tracks[0]))}</span>`;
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
        <div class="subtitle-cue-status" aria-live="polite"></div>
        <div class="subtitle-cues"></div>
        <button type="button" class="subtitle-load-more" data-subtitle-more hidden>Load more</button>
      </div>
    `;
    panel.addEventListener('click', event => {
      const toggle = event.target.closest('[data-subtitle-toggle]');
      if (toggle instanceof HTMLButtonElement) {
        const expanded = toggle.getAttribute('aria-expanded') === 'true';
        setTranscriptExpanded(panel, !expanded);
        if (!expanded && !panel.querySelector('.subtitle-cue')) {
          void loadCuePage(panel, host, false);
        }
        return;
      }
      const loadMore = event.target.closest('[data-subtitle-more]');
      if (loadMore instanceof HTMLButtonElement) {
        void loadCuePage(panel, host, true);
      }
    });
    panel.addEventListener('change', event => {
      const select = event.target.closest('[data-subtitle-track]');
      if (!(select instanceof HTMLSelectElement)) return;
      panel.dataset.subtitleTrackId = select.value;
      panel.dataset.subtitleNextOffset = '0';
      panel.querySelector('.subtitle-cues')?.replaceChildren();
      const status = panel.querySelector('.subtitle-cue-status');
      if (status instanceof HTMLElement) status.textContent = '';
      const loadMore = panel.querySelector('[data-subtitle-more]');
      if (loadMore instanceof HTMLButtonElement) loadMore.hidden = true;
      const toggle = panel.querySelector('[data-subtitle-toggle]');
      if (
        toggle instanceof HTMLButtonElement
        && toggle.getAttribute('aria-expanded') === 'true'
      ) {
        void loadCuePage(panel, host, false);
      }
    });
    return panel;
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
    search: {
      capability: 'subtitle_search',
      catalogCount: status => Number(status?.pluginStatus?.database?.mediaCount || 0),
      decorateCoreResults,
      decorateCoreResultCard,
      label: 'Subtitles',
      searchField: {
        key: 'subtitles',
        label: 'Subtitles',
        defaultEnabled: true,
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
      capability: 'video_subtitle_tracks',
      render: renderVideoPanel,
    },
    clipDetail: {
      capability: 'video_subtitle_tracks',
      render: renderClipPanel,
    },
  });
})();
