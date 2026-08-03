(() => {
  'use strict';

  const browserApi = window.YTLibraryBrowserPlugins;
  if (!browserApi || browserApi.apiVersion !== 1) return;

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

  function snippetHtml(value, escapeHtml) {
    return escapeHtml(value)
      .replaceAll('&lt;mark&gt;', '<mark>')
      .replaceAll('&lt;/mark&gt;', '</mark>');
  }

  function plainSnippet(value) {
    return String(value || '').replaceAll('<mark>', '').replaceAll('</mark>', '');
  }

  async function fetchSearch({ query, limit, offset }, host) {
    const payload = await host.requestJson('search', { q: query, limit, offset });
    const hits = payload.hits || [];
    const libraryVideos = typeof host.libraryVideos === 'function'
      ? await host.libraryVideos(hits.map(hit => hit.video_id))
      : new Map();
    return {
      total: Number(payload.total || 0),
      totalIsExact: payload.totalIsExact !== false,
      results: hits.map(hit => ({
        ...hit,
        libraryVideo: libraryVideos.get(String(hit.video_id || '')) || null,
      })),
    };
  }

  async function decorateCoreResults(results, host) {
    if (!host.supports('video_subtitle_availability')) return;
    const videoIds = [...new Set(
      results.map(result => result?.item?.video_id || '').filter(Boolean)
    )];
    const available = new Set();
    for (let start = 0; start < videoIds.length; start += 100) {
      const payload = await host.requestJson('videos', {
        id: videoIds.slice(start, start + 100),
      });
      for (const [videoId, status] of Object.entries(payload.videos || {})) {
        if (status.hasSubtitles) available.add(videoId);
      }
    }
    for (const result of results) {
      const video = result?.item;
      if (!video || !available.has(video.video_id)) continue;
      const badges = Array.isArray(video.plugin_badges) ? video.plugin_badges : [];
      if (!badges.some(badge => badge.label === 'Subtitles')) {
        video.plugin_badges = [...badges, { label: 'Subtitles' }];
      }
    }
  }

  function renderSearchResult(hit, host) {
    const videoId = String(hit.video_id || '');
    const startMs = Number(hit.start_ms || 0);
    const title = String(hit.media_title || '') || videoId;
    const escapeHtml = host.ui.escapeHtml;
    const catalogItem = Number(hit.catalog_item || 0) === 1;
    const searchDetails = [
      `<span>${escapeHtml(timestampLabel(startMs))}</span>`,
      hit.language_tag ? `<span>${escapeHtml(hit.language_tag)}</span>` : '',
    ];
    const options = catalogItem
      ? {
          resultKind: 'Video',
          badges: [{ label: 'Subtitles' }],
        }
      : {
          resultKind: 'Subtitle',
          externalUrl: videoId ? watchUrl(videoId, startMs) : '',
          badges: hit.is_original ? [{ label: 'Original track' }] : [],
          details: searchDetails,
          description: plainSnippet(hit.snippet),
        };
    const card = hit.libraryVideo && typeof host.ui.createSearchVideoCard === 'function'
      ? host.ui.createSearchVideoCard(hit.libraryVideo, options)
      : host.ui.createVideoCard({
          ...options,
          thumbnailPath: '',
          progressVideo: {},
          title,
          localUrl: videoId ? host.ui.localVideoHref(videoId) : '',
          externalUrl: options.externalUrl === undefined
            ? (videoId ? watchUrl(videoId, 0) : '')
            : options.externalUrl,
          details: [
            ...(options.details || []),
            videoId ? `<span>${escapeHtml(videoId)}</span>` : '',
          ],
          channelHtml: '',
          watchedHtml: '',
          sparklineHtml: '',
          description: options.description || '',
        });
    const snippet = catalogItem ? null : card.querySelector('.description');
    if (snippet instanceof HTMLElement) {
      snippet.classList.add('subtitle-hit-snippet');
      snippet.innerHTML = snippetHtml(String(hit.snippet || ''), escapeHtml);
    }
    return card;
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

  async function loadCuePage(panel, host, append) {
    const videoId = panel.dataset.subtitlePanel || '';
    const select = panel.querySelector('[data-subtitle-track]');
    const trackId = select?.value || panel.dataset.subtitleTrackId || '';
    const cues = panel.querySelector('.subtitle-cues');
    const status = panel.querySelector('.subtitle-cue-status');
    const button = panel.querySelector('[data-subtitle-load]');
    if (!videoId || !trackId || !(cues instanceof HTMLElement)) return;
    const offset = append ? Number(panel.dataset.subtitleNextOffset || 0) : 0;
    if (button instanceof HTMLButtonElement) button.disabled = true;
    if (status instanceof HTMLElement) status.textContent = 'Loading transcript...';
    try {
      const payload = await host.requestJson(
        `videos/${encodeURIComponent(videoId)}/tracks/${encodeURIComponent(trackId)}/cues`,
        { limit: 250, offset },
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
        button.textContent = 'Load more';
      }
    } catch (error) {
      if (status instanceof HTMLElement) {
        status.textContent = error instanceof Error ? error.message : String(error);
      }
    } finally {
      if (button instanceof HTMLButtonElement) button.disabled = false;
    }
  }

  async function renderVideoPanel(videoId, host) {
    if (!host.supports('video_subtitle_cues')) return null;
    const payload = await host.requestJson(`videos/${encodeURIComponent(videoId)}/tracks`);
    const tracks = preferredTracks(payload.tracks || []);
    if (!tracks.length) return null;
    const escapeHtml = host.ui.escapeHtml;
    const panel = document.createElement('article');
    panel.className = 'card subtitle-panel';
    panel.dataset.subtitlePanel = videoId;
    panel.dataset.subtitleTrackId = String(tracks[0].track_id);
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
          <button type="button" data-subtitle-load>Show transcript</button>
        </div>
      </div>
      <div class="subtitle-cue-status" aria-live="polite"></div>
      <div class="subtitle-cues"></div>
    `;
    panel.addEventListener('click', event => {
      const button = event.target.closest('[data-subtitle-load]');
      if (!(button instanceof HTMLButtonElement)) return;
      void loadCuePage(panel, host, Number(panel.dataset.subtitleNextOffset || 0) > 0);
    });
    panel.addEventListener('change', event => {
      const select = event.target.closest('[data-subtitle-track]');
      if (!(select instanceof HTMLSelectElement)) return;
      panel.dataset.subtitleTrackId = select.value;
      panel.dataset.subtitleNextOffset = '0';
      panel.querySelector('.subtitle-cues')?.replaceChildren();
      const status = panel.querySelector('.subtitle-cue-status');
      if (status instanceof HTMLElement) status.textContent = '';
      const button = panel.querySelector('[data-subtitle-load]');
      if (button instanceof HTMLButtonElement) {
        button.hidden = false;
        button.textContent = 'Show transcript';
      }
    });
    return panel;
  }

  browserApi.register({
    id: 'subtitles',
    search: {
      capability: 'subtitle_search',
      catalogCount: status => Number(status?.pluginStatus?.database?.mediaCount || 0),
      decorateCoreResults,
      fetch: fetchSearch,
      fetchEmptyQuery: true,
      forceRelevance: true,
      hashParam: 'subtitles',
      label: 'Subtitles',
      preset: {
        id: 'subtitles',
        label: 'Subtitles',
        section: 'videos',
        sort: 'relevance',
        preserveQuery: true,
        emptyMessage: ({ query }) => query
          ? 'No subtitle matches.'
          : 'No videos with subtitles.',
      },
      preferenceKey: 'plugins.subtitles.search',
      renderResult: renderSearchResult,
    },
    videoDetail: {
      capability: 'video_subtitle_tracks',
      render: renderVideoPanel,
    },
  });
})();
