// WebNovel Reader Controller for BYoB
const Reader = {
  currentNovel: null,
  currentVolumeId: null,
  currentChapter: null,
  chapterList: [],
  volumes: [],
  targetParagraphIndex: 0,
  targetScrollPercent: 0,
  isControlsVisible: true,
  scrollDebounce: null,
  lastScrollY: 0,
  // Titles come from uploaded files, so they must be escaped before going into innerHTML. Entities already present in
  // a stored title ("Tom &amp; Jerry") are decoded first so they keep displaying the way they always did.
  plain(text) {
    if (text === null || text === undefined || text === '') return '';
    const decoder = document.createElement('textarea');
    decoder.innerHTML = String(text);
    return decoder.value;
  },

  esc(text) {
    return this.plain(text)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#039;');
  },

  // Resolves with `fallback` if `promise` has not settled in `ms`. IndexedDB on iOS can hang indefinitely after the app
  // has been in the background, and one hung await here used to freeze read aloud at the chapter boundary for good.
  withTimeout(promise, ms, fallback = null) {
    return new Promise((resolve) => {
      const timer = setTimeout(() => resolve(fallback), ms);
      Promise.resolve(promise).then(
        (value) => { clearTimeout(timer); resolve(value); },
        () => { clearTimeout(timer); resolve(fallback); }
      );
    });
  },

  // Chapters read-aloud has preloaded, so crossing a chapter boundary needs no network round trip
  chapterCache: new Map(),

  init() {
    if ('scrollRestoration' in history) {
      history.scrollRestoration = 'manual';
    }
    this.bindScroll();
    this.bindCenterScreenTap();
    this.trackTopBarHeight();
    this.keepPlaceWhenTurned();
    this.initOverscrollNavigation();
    this.bindDesktopHover();
    this.bindKeyboardShortcuts();
    this.applyBionicSettings();

    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'hidden') {
        this.flushPendingProgress();
      } else if (document.visibilityState === 'visible') {
        this.checkRemoteSync();
      }
    });
    window.addEventListener('focus', () => {
      this.checkRemoteSync();
    });
    window.addEventListener('pagehide', () => {
      this.flushPendingProgress();
    });
    window.addEventListener('beforeunload', () => {
      this.flushPendingProgress();
    });
  },

  bindDesktopHover() {
    window.addEventListener('mousemove', (e) => {
      if (!this.currentChapter || document.getElementById('readerView').style.display === 'none') return;
      // Moving cursor to within 90px of the top edge un-hides top navigation bar on desktop
      if (e.clientY <= 90) {
        const topBar = document.getElementById('readerTopBar');
        if (topBar && topBar.classList.contains('minimized')) {
          topBar.classList.remove('minimized');
          this.isControlsVisible = true;
        }
      }
    }, { passive: true });
  },

  bindKeyboardShortcuts() {
    window.addEventListener('keydown', (e) => {
      if (document.getElementById('readerView').style.display === 'none') return;
      if (e.target.closest('input, textarea, select')) return;

      if (e.key === 'm' || e.key === 'M') {
        e.preventDefault();
        App.toggleMasterPanel('tabChapters');
      } else if (e.key === 'Escape') {
        App.closeMasterPanel();
      }
    });
  },

  bindScroll() {
    window.addEventListener('scroll', () => {
      if (!this.currentChapter || document.getElementById('readerView').style.display === 'none') return;

      const currentScrollY = window.scrollY;
      const topBar = document.getElementById('readerTopBar');
      const floatBar = document.getElementById('readerFloatingBar');

      // Auto-minimize when scrolling down, show when scrolling up
      if (currentScrollY > 80) {
        if (currentScrollY > this.lastScrollY + 12) {
          if (topBar) topBar.classList.add('minimized');
          if (floatBar) floatBar.classList.add('minimized');
          this.isControlsVisible = false;
        } else if (currentScrollY < this.lastScrollY - 15) {
          if (topBar) topBar.classList.remove('minimized');
          if (floatBar) floatBar.classList.remove('minimized');
          this.isControlsVisible = true;
        }
      } else {
        if (topBar) topBar.classList.remove('minimized');
        if (floatBar) floatBar.classList.remove('minimized');
        this.isControlsVisible = true;
      }
      this.lastScrollY = currentScrollY;

      // Whole-book reading progress calculation across all volumes & chapters
      this.updateProgressPill(currentScrollY);

      // Invalidate pending sleep timer resume prompt if user continues scrolling to read
      if (window.TTSEngine && window.TTSEngine.sleepModeExpired) {
        if (!window.TTSEngine.sleepExpiredAt || (Date.now() - window.TTSEngine.sleepExpiredAt > 1000)) {
          if (window.App && typeof window.App.cancelPendingSleepResume === 'function') {
            window.App.cancelPendingSleepResume();
          }
        }
      }

      // Silently debounce saving progress to cloud without toasts. A scroll that lands while a position is being
      // restored must still be saved, so the timer waits out the restore instead of discarding the scroll.
      const armSave = (delay) => {
        if (this.scrollDebounce) clearTimeout(this.scrollDebounce);
        this.scrollDebounce = setTimeout(() => {
          if (this.isRestoringScroll) {
            armSave(250);
            return;
          }
          this.saveCurrentProgress();
        }, delay);
      };
      armSave(500);
    }, { passive: true });
  },

  updateProgressPill(scrollY = window.scrollY) {
    if (!this.currentChapter) return;
    const docHeight = document.documentElement.scrollHeight - window.innerHeight;
    const chapterScrollFrac = docHeight > 0 ? Math.min(1, Math.max(0, scrollY / docHeight)) : 0;
    
    let overallPercent = 0;
    const totalCh = (this.chapterList && this.chapterList.length) ? this.chapterList.length : 1;
    let chIdx = 0;
    if (typeof this.currentChapter.global_index === 'number' && this.currentChapter.global_index >= 1) {
      chIdx = this.currentChapter.global_index - 1;
    } else {
      chIdx = this.chapterList.findIndex(c => c.id === this.currentChapter.id);
      if (chIdx < 0) chIdx = 0;
    }
    overallPercent = Math.min(100, Math.max(0, ((chIdx + chapterScrollFrac) / totalCh) * 100));
    
    const pill = document.getElementById('readerProgressPill');
    if (pill) {
      pill.textContent = `${Math.round(overallPercent)}%`;
      pill.title = `Overall Book Progress: ${overallPercent.toFixed(1)}% (Chapter ${(this.currentChapter && this.currentChapter.global_index) || (chIdx + 1)} of ${totalCh})`;
    }
  },

  // Height covered at the top of the screen (status bar strip + top bar when it is showing)
  getTopInset() {
    let inset = 0;
    const scrim = document.querySelector('.safe-area-scrim');
    if (scrim) {
      const r = scrim.getBoundingClientRect();
      if (r.height > 0 && r.top <= 0) inset = Math.max(inset, r.bottom);
    }
    const topBar = document.getElementById('readerTopBar');
    if (topBar && !topBar.classList.contains('minimized')) {
      const r = topBar.getBoundingClientRect();
      const cs = window.getComputedStyle(topBar);
      if (r.height > 0 && r.top <= 1 && cs.visibility !== 'hidden' && parseFloat(cs.opacity || '1') > 0.05) {
        inset = Math.max(inset, r.bottom);
      }
    }
    return Math.max(0, Math.min(inset, window.innerHeight * 0.5));
  },

  // The first paragraph he can see under the top bar: the spot that gets saved and where read aloud starts
  getTopVisibleParagraph() {
    const paras = document.querySelectorAll('#readerContent .reader-paragraph, #readerContent .reader-heading');
    const line = this.getTopInset() + 4;
    for (let i = 0; i < paras.length; i++) {
      const rect = paras[i].getBoundingClientRect();
      if (rect.height === 0 && rect.width === 0) continue;
      if (rect.bottom > line) {
        return { el: paras[i], index: i, pid: parseInt(paras[i].getAttribute('data-pid') || '0', 10) || 0 };
      }
    }
    return { el: paras[0] || null, index: 0, pid: paras[0] ? (parseInt(paras[0].getAttribute('data-pid') || '0', 10) || 0) : 0 };
  },

  getVisibleParagraphIndex() {
    return this.getTopVisibleParagraph().pid;
  },

  getVisibleParagraphListIndex() {
    return this.getTopVisibleParagraph().index;
  },

  // Put a paragraph just under the top bar (scrollIntoView alone hides it behind the bar)
  scrollParagraphToTop(el) {
    if (!el) return;
    const y = window.scrollY + el.getBoundingClientRect().top - this.getTopInset() - 8;
    window.scrollTo(0, Math.max(0, y));
  },

  bindCenterScreenTap() {
    // Tapping the reading text or screen center opens menu / controls
    const wrapper = document.getElementById('readerBodyWrapper');
    if (!wrapper) return;

    // On Android the browser sends the click of the same tap a few ms after pointerup, to whatever is under the
    // finger by then: the menu's own backdrop, which closed the menu again before it was seen. Drop that one click.
    let openedAt = -Infinity;
    window.addEventListener('click', (e) => {
      if (e.timeStamp - openedAt > 400) return;
      openedAt = -Infinity;
      if (wrapper.contains(e.target)) return;
      e.preventDefault();
      e.stopImmediatePropagation();
    }, true);

    wrapper.addEventListener('pointerup', (e) => {
      // Don't trigger on buttons, links, or inputs
      if (e.target.closest('button, a, input, select')) return;

      // If text selection is active, ignore
      const selection = window.getSelection();
      if (selection && selection.toString().length > 0) return;

      // Mobile: slide up quick sheet
      if (window.innerWidth <= 768) {
        if (e.pointerType === 'touch') openedAt = e.timeStamp;
        if (window.App && typeof window.App.openMobileQuickSheet === 'function') {
          window.App.openMobileQuickSheet();
        } else {
          App.toggleMasterPanel();
        }
      } else {
        // Desktop Mac/PC: unhide top bar and toggle master panel
        const topBar = document.getElementById('readerTopBar');
        if (topBar && topBar.classList.contains('minimized')) {
          topBar.classList.remove('minimized');
          this.isControlsVisible = true;
        } else {
          App.toggleMasterPanel('tabChapters');
        }
      }
    });
  },

  initOverscrollNavigation() {
    let startY = 0;
    let isTracking = false;
    let atTop = false;
    let atBottom = false;

    window.addEventListener('touchstart', (e) => {
      if (e.touches.length !== 1) return;
      if (document.getElementById('readerView').style.display === 'none') return;

      const scrollY = window.scrollY || window.pageYOffset;
      const docHeight = document.documentElement.scrollHeight;
      const winHeight = window.innerHeight;

      atTop = scrollY <= 25;
      atBottom = (scrollY + winHeight) >= (docHeight - 65);

      if (atTop || atBottom) {
        startY = e.touches[0].clientY;
        isTracking = true;
      } else {
        isTracking = false;
      }
    }, { passive: true });

    window.addEventListener('touchmove', (e) => {
      const currentY = e.touches[0].clientY;
      const scrollY = window.scrollY || window.pageYOffset;
      const docHeight = document.documentElement.scrollHeight;
      const winHeight = window.innerHeight;

      // Allow tracking even if top/bottom reached during active continuous scroll
      if (!isTracking) {
        if ((scrollY + winHeight) >= (docHeight - 65) && currentY < startY) {
          atBottom = true;
          startY = currentY;
          isTracking = true;
        } else if (scrollY <= 25 && currentY > startY) {
          atTop = true;
          startY = currentY;
          isTracking = true;
        } else {
          return;
        }
      }

      const diffY = currentY - startY;

      // Pull down at top -> previous chapter positioned at bottom
      if (atTop && diffY > 6) {
        const topInd = document.getElementById('overscrollTopIndicator');
        const topText = document.getElementById('overscrollTopText');
        if (topInd) {
          topInd.classList.add('pulling');
          topInd.style.opacity = Math.min(1, diffY / 25);
          if (diffY > 20) {
            topInd.classList.add('armed');
            if (topText) topText.textContent = 'Release to load previous chapter';
          } else {
            topInd.classList.remove('armed');
            if (topText) topText.textContent = 'Scroll up for previous chapter';
          }
        }
      }

      // Pull up at bottom -> next chapter
      if (atBottom && diffY < -6) {
        const botInd = document.getElementById('overscrollBottomIndicator');
        const botText = document.getElementById('overscrollBottomText');
        const absDiff = Math.abs(diffY);
        if (botInd) {
          botInd.style.opacity = Math.min(1, absDiff / 25);
          if (absDiff > 20) {
            botInd.classList.add('armed');
            if (botText) botText.textContent = 'Release to load next chapter';
          } else {
            botInd.classList.remove('armed');
            if (botText) botText.textContent = 'Scroll down for next chapter';
          }
        }
      }
    }, { passive: true });

    window.addEventListener('touchend', () => {
      if (!isTracking) return;
      isTracking = false;

      const topInd = document.getElementById('overscrollTopIndicator');
      const botInd = document.getElementById('overscrollBottomIndicator');

      if (topInd && topInd.classList.contains('armed')) {
        topInd.classList.remove('armed', 'pulling');
        topInd.style.opacity = '0';
        this.loadPrevChapter(false, true);
      } else if (topInd) {
        topInd.style.opacity = '0';
        topInd.classList.remove('armed', 'pulling');
      }

      if (botInd && botInd.classList.contains('armed')) {
        botInd.classList.remove('armed');
        botInd.style.opacity = '0';
        this._pulledAt = Date.now();
        this.loadNextChapter();
      } else if (botInd) {
        botInd.style.opacity = '0';
        botInd.classList.remove('armed');
      }
    });

    // Wheel / trackpad scroll-to-next/prev-chapter support
    let wheelAtBottomCount = 0;
    let wheelAtTopCount = 0;
    let wheelTopDelta = 0;
    let wheelBottomDelta = 0;
    let wheelTimer = null;
    let wheelTopTimer = null;
    window.addEventListener('wheel', (e) => {
      this._lastWheelAt = Date.now();
      if (document.getElementById('readerView').style.display === 'none') return;
      const scrollY = window.scrollY || window.pageYOffset;
      const docHeight = document.documentElement.scrollHeight;
      const winHeight = window.innerHeight;

      // Wheel down at bottom -> next chapter
      if (e.deltaY > 0 && (scrollY + winHeight) >= (docHeight - 25)) {
        wheelAtBottomCount++;
        wheelBottomDelta += Math.abs(e.deltaY);
        const botInd = document.getElementById('overscrollBottomIndicator');
        const botText = document.getElementById('overscrollBottomText');
        if (botInd) {
          botInd.style.opacity = '1';
          botInd.classList.add('armed');
          if (botText) botText.textContent = 'Continuing scroll loads next chapter...';
        }

        clearTimeout(wheelTimer);
        wheelTimer = setTimeout(() => {
          if (wheelAtBottomCount >= 2 || wheelBottomDelta >= 40) {
            wheelAtBottomCount = 0;
            wheelBottomDelta = 0;
            if (botInd) {
              botInd.classList.remove('armed');
              botInd.style.opacity = '0';
            }
            this._pulledAt = Date.now();
            this.loadNextChapter();
          } else {
            wheelAtBottomCount = 0;
            wheelBottomDelta = 0;
            if (botInd) {
              botInd.classList.remove('armed');
              botInd.style.opacity = '0';
            }
          }
        }, 220);
      }

      // Wheel up at top -> previous chapter positioned at bottom
      if (e.deltaY < 0 && scrollY <= 25) {
        wheelAtTopCount++;
        wheelTopDelta += Math.abs(e.deltaY);
        const topInd = document.getElementById('overscrollTopIndicator');
        const topText = document.getElementById('overscrollTopText');
        if (topInd) {
          topInd.style.opacity = '1';
          topInd.classList.add('armed');
          if (topText) topText.textContent = 'Continuing scroll loads previous chapter...';
        }

        clearTimeout(wheelTopTimer);
        wheelTopTimer = setTimeout(() => {
          if (wheelAtTopCount >= 2 || wheelTopDelta >= 40) {
            wheelAtTopCount = 0;
            wheelTopDelta = 0;
            if (topInd) {
              topInd.classList.remove('armed');
              topInd.style.opacity = '0';
            }
            this.loadPrevChapter(false, true);
          } else {
            wheelAtTopCount = 0;
            wheelTopDelta = 0;
            if (topInd) {
              topInd.classList.remove('armed');
              topInd.style.opacity = '0';
            }
          }
        }, 220);
      }
    }, { passive: true });
  },

  // The reading column clears the fixed top bar through --reader-bar-h. Measuring beats a magic
  // number: the bar grows with the status-bar inset, the font size and the buttons inside it.
  trackTopBarHeight() {
    const topBar = document.getElementById('readerTopBar');
    if (!topBar) return;
    const apply = () => {
      // offsetHeight ignores the hide transform, so the value survives the bar auto-hiding.
      const h = topBar.offsetHeight;
      if (h > 0) document.documentElement.style.setProperty('--reader-bar-h', `${h}px`);
    };
    apply();
    if (typeof ResizeObserver !== 'undefined') {
      new ResizeObserver(apply).observe(topBar);
    }
    window.addEventListener('orientationchange', () => setTimeout(apply, 250));
    window.addEventListener('resize', apply, { passive: true });
  },

  // Turning the phone (or resizing the window) re-wraps every line, so the same scroll height is another part of the
  // chapter. Remember the line at the top while the page rests, and put that line back once the width has changed.
  keepPlaceWhenTurned() {
    let spot = null, timer = null, holdUntil = 0, width = window.innerWidth;
    const reading = () => this.currentChapter && document.getElementById('readerView').style.display !== 'none';
    const note = () => {
      if (!reading() || this.isRestoringScroll) return;
      const { el } = this.getTopVisibleParagraph();
      if (!el) return;
      const box = el.getBoundingClientRect();
      const line = this.getTopInset() + 4;
      // How far into the paragraph the top line is; negative when the paragraph starts below it
      spot = { el, top: window.scrollY <= 2, part: box.height > 0 && box.top < line ? (line - box.top) / box.height : 0, gap: Math.max(0, box.top - line) };
    };
    const rest = () => {
      clearTimeout(timer);
      timer = setTimeout(note, Math.max(150, holdUntil - Date.now()));
    };
    this.notePlace = rest;
    window.addEventListener('scroll', rest, { passive: true });
    window.addEventListener('resize', () => {
      if (window.innerWidth === width) return; // the phone's own address bar sliding in or out
      width = window.innerWidth;
      holdUntil = Date.now() + 400;
      clearTimeout(timer);
      if (!reading() || this.isRestoringScroll || !spot || !spot.el.isConnected) return;
      const put = () => {
        if (!spot || !spot.el.isConnected) return;
        const box = spot.el.getBoundingClientRect();
        const line = this.getTopInset() + 4;
        window.scrollTo(0, spot.top ? 0 : Math.max(0, window.scrollY + box.top + spot.part * box.height - spot.gap - line));
      };
      requestAnimationFrame(put);
      setTimeout(put, 250); // the bar's height and late layout settle a moment after the turn
      rest();
    }, { passive: true });
  },

  // Bigger letters, wider lines or bionic text re-wrap the chapter under the reader. Whatever `change` does to the text,
  // the line at the top of the screen stays where it was.
  keepLineWhile(change) {
    const view = document.getElementById('readerView');
    const reading = this.currentChapter && view && view.style.display !== 'none' && !this.isRestoringScroll;
    const { el, index } = reading ? this.getTopVisibleParagraph() : {};
    if (!el || window.scrollY <= 2) return change();
    const line = this.getTopInset() + 4;
    const was = el.getBoundingClientRect();
    const part = was.height > 0 && was.top < line ? (line - was.top) / was.height : 0;
    const gap = Math.max(0, was.top - line);
    const result = change();
    // Bionic text draws the chapter again, so the paragraph is a new element with the same number
    const now = el.isConnected ? el : document.querySelectorAll('#readerContent .reader-paragraph, #readerContent .reader-heading')[index];
    if (now) {
      const box = now.getBoundingClientRect();
      const move = box.top + part * box.height - gap - line;
      if (Math.abs(move) > 1) window.scrollTo({ top: Math.max(0, window.scrollY + move), behavior: 'instant' });
    }
    if (this.notePlace) this.notePlace();
    return result;
  },

  // The finger that pulled the next chapter in often leaves the page still gliding, and a saved chapter opens at once,
  // so the glide used to carry on past its first lines. Hold the top until the glide is over or a finger comes down.
  // A mouse wheel that is still being turned is part of the same pull, also on a slow computer where its steps come
  // in late: it counts as new only after half a second and a short rest. Never longer than a second and a half.
  holdChapterTop() {
    const from = Date.now(), REST = 250;
    let lastWheel = Math.max(from - REST, this._lastWheelAt || 0), ended = false;
    const wheel = () => {
      const now = Date.now(), rested = now - lastWheel > REST;
      lastWheel = now;
      if (now - from > 500 && rested) end();
    };
    const hold = () => { if (!ended && window.scrollY > 0) window.scrollTo(0, 0); };
    const end = () => {
      ended = true;
      clearTimeout(timer);
      window.removeEventListener('scroll', hold);
      window.removeEventListener('wheel', wheel);
      ['touchstart', 'keydown'].forEach(t => window.removeEventListener(t, end));
    };
    const due = () => {
      const now = Date.now(), left = Math.min(lastWheel + REST, from + 1500) - now;
      if (left > 0) timer = setTimeout(due, left); else end();
    };
    let timer = setTimeout(due, 900);
    window.addEventListener('scroll', hold, { passive: true });
    window.addEventListener('wheel', wheel, { passive: true });
    ['touchstart', 'keydown'].forEach(t => window.addEventListener(t, end, { passive: true }));
  },

  toggleControls() {
    this.isControlsVisible = !this.isControlsVisible;
    const topBar = document.getElementById('readerTopBar');
    const floatBar = document.getElementById('readerFloatingBar');
    if (topBar) topBar.classList.toggle('minimized', !this.isControlsVisible);
    if (floatBar) floatBar.classList.toggle('minimized', !this.isControlsVisible);
  },

  showControls() {
    this.isControlsVisible = true;
    const topBar = document.getElementById('readerTopBar');
    const floatBar = document.getElementById('readerFloatingBar');
    if (topBar) topBar.classList.remove('minimized');
    if (floatBar) floatBar.classList.remove('minimized');
  },

  async openNovel(novelId, resume = true) {
    App.showLoading('Opening novel...');
    try {
      const userId = SyncService.currentUserId || Storage.getUserId() || 'universal_device_mirror';
      let data = null;

      // 1. Attempt network fetch if online
      if (navigator.onLine && userId !== 'offline_user') {
        try {
          const held = await Quick.get('book:' + novelId);
          const controller = new AbortController();
          const timer = setTimeout(() => controller.abort(), 15000);
          const res = await fetch(`/api/novels/${encodeURIComponent(novelId)}?user_id=${encodeURIComponent(userId)}&lite=1&have=${held ? held.tag : ''}`, { signal: controller.signal });
          clearTimeout(timer);
          if (res.ok) {
            data = await res.json();
            if (data.unchanged) {
              data.volumes = held.volumes;
              data.chapters = held.chapters;
            } else if (data.list_tag) {
              Quick.set('book:' + novelId, { tag: data.list_tag, volumes: data.volumes, chapters: data.chapters });
            }
            if (data.novel) App.fillCovers(userId, [data.novel]);
          }
        } catch (netErr) {
          console.warn('Network novel fetch failed, attempting offline cache:', netErr);
        }
      }

      // 2. Offline Fallback from IndexedDB
      if (!data || !data.novel) {
        if (typeof IDB !== 'undefined') {
          data = await IDB.getNovelData(userId, novelId);
        }
      }

      if (!data || !data.novel) {
        throw new Error('Novel not found or not cached offline on this device.');
      }

      this.currentNovel = data.novel;
      this._listTag = data.list_tag || '';
      this.volumes = data.volumes || [];
      this.chapterList = data.chapters || [];
      this._tocKey = null; // rebuild the chapter list once for this book

      let targetChapterId = null;
      let targetPid = 0;
      let targetPercent = 0;

      const local = Storage.getLocalProgress(novelId, userId);
      if (resume) {
        const hasCloud = !!(data.progress && data.progress.chapter_id);
        const hasLocal = !!(local && local.chapterId);

        const cloudChIdx = hasCloud ? this.chapterList.findIndex(c => c.id === data.progress.chapter_id) : -1;
        const localChIdx = hasLocal ? this.chapterList.findIndex(c => c.id === local.chapterId) : -1;

        let chooseSource = null;

        if (hasLocal && hasCloud) {
          const localTime = local.savedAt || 0;
          const cloudTime = (data.progress.updated_at || 0) * 1000;

          if (localChIdx !== -1 && cloudChIdx !== -1) {
            if (localChIdx > cloudChIdx) {
              // Local device is on a chapter ahead in the novel: local wins unless cloud is much newer (>60s)
              chooseSource = (cloudTime > localTime + 60000) ? 'cloud' : 'local';
            } else if (cloudChIdx > localChIdx) {
              // Cloud is on a chapter ahead in the novel: cloud wins unless local was an intentional backward jump (>60s)
              chooseSource = (localTime > cloudTime + 60000) ? 'local' : 'cloud';
            } else {
              // Same chapter: newer timestamp wins (with slight local device preference if within 2s)
              if (Math.abs(localTime - cloudTime) <= 2000) {
                chooseSource = (localTime >= cloudTime) ? 'local' : 'cloud';
              } else {
                chooseSource = (localTime > cloudTime) ? 'local' : 'cloud';
              }
            }
          } else {
            // Fallback timestamp comparison if indices cannot be resolved
            if (localTime > 0 && cloudTime > 0 && Math.abs(localTime - cloudTime) > 2000) {
              chooseSource = (localTime > cloudTime) ? 'local' : 'cloud';
            } else {
              chooseSource = (localTime >= cloudTime) ? 'local' : 'cloud';
            }
          }
        } else if (hasLocal) {
          chooseSource = 'local';
        } else if (hasCloud) {
          chooseSource = 'cloud';
        }
        // A saved spot on a chapter that no longer exists (chapters were joined on another
        // device) must not win over one that still resolves.
        if (chooseSource === 'local' && localChIdx === -1 && cloudChIdx !== -1) chooseSource = 'cloud';
        if (chooseSource === 'cloud' && cloudChIdx === -1 && localChIdx !== -1) chooseSource = 'local';

        if (chooseSource === 'local') {
          targetChapterId = local.chapterId;
          targetPid = local.paragraphIndex || 0;
          targetPercent = local.scrollPercent || 0;

          // Ensure cloud is in sync with this device position immediately
          SyncService.syncReadingProgress(
            novelId,
            local.volumeId || this.currentVolumeId || 'vol_default',
            targetChapterId,
            targetPid,
            targetPercent,
            {
              // A place read on another device comes without these three: work them out from the chapter list
              chapterTitle: local.chapterTitle || ((this.chapterList[localChIdx] || {}).title || ''),
              globalIndex: local.globalIndex || localChIdx + 1 || 1,
              overallPercent: local.overallPercent !== undefined ? local.overallPercent
                : Math.min(100, Math.max(0, ((Math.max(0, localChIdx) + (targetPercent / 100)) / (this.chapterList.length || 1)) * 100))
            },
            true
          );
        } else if (chooseSource === 'cloud') {
          targetChapterId = data.progress.chapter_id;
          targetPid = data.progress.paragraph_index || 0;
          targetPercent = data.progress.scroll_percent || 0;

          // Resolve chapter global index and title from chapterList
          const chObj = this.chapterList.find(c => c.id === targetChapterId);
          const chIdx = chObj ? (chObj.global_index ? chObj.global_index - 1 : this.chapterList.indexOf(chObj)) : 0;
          const totalCh = this.chapterList.length || 1;
          const cloudOverall = Math.min(100, Math.max(0, ((chIdx + (targetPercent / 100)) / totalCh) * 100));

          // Update local cache with latest cloud reading position
          Storage.saveLocalProgress(novelId, {
            volumeId: data.progress.volume_id,
            chapterId: targetChapterId,
            paragraphIndex: targetPid,
            scrollPercent: targetPercent,
            chapterTitle: chObj ? chObj.title : '',
            globalIndex: chObj ? (chObj.global_index || chIdx + 1) : 1,
            overallPercent: cloudOverall,
            savedAt: (data.progress.updated_at || 0) * 1000
          }, userId);
        }
      }

      if (!targetChapterId && this.chapterList.length > 0) {
        targetChapterId = this.chapterList[0].id;
      }

      if (!targetChapterId) {
        throw new Error('This novel has no chapters.');
      }

      this.targetParagraphIndex = targetPid;
      this.targetScrollPercent = targetPercent;

      // Switch to reader view FIRST so container layout and dimensions exist before scrolling
      App.switchView('reader', false);
      await this.loadChapter(targetChapterId, true);
    } catch (e) {
      App.hideLoading();
      alert('Could not open novel: ' + e.message);
    }
  },

  async loadChapter(chapterId, scrollToTarget = false, isTtsAdvance = false, scrollToBottom = false) {
    if (!isTtsAdvance && window.TTSEngine && window.TTSEngine.sleepModeExpired) {
      if (window.App && typeof window.App.cancelPendingSleepResume === 'function') {
        window.App.cancelPendingSleepResume();
      }
    }
    // Request token: a slower earlier load must not render over (or be saved after) a newer tap
    const seq = this._loadSeq = (this._loadSeq || 0) + 1;
    try {
      const userId = SyncService.currentUserId || Storage.getUserId() || 'universal_device_mirror';
      // A copy made from this very version of the book is what the server would send, so the page turns at once.
      // The book's version is asked for every time it is opened or the app comes back.
      let ch = isTtsAdvance ? null : await this.currentCopy(chapterId);
      if (seq !== this._loadSeq) return null;
      let isSaved = !!ch;
      if (!ch) App.showLoading('Loading chapter...');

      // 0. Read-aloud advancing to the next chapter: use the preloaded copy so the audio gap stays tiny
      if (isTtsAdvance) {
        ch = this.chapterCache.get(chapterId) || null;
        if (!ch && typeof IDB !== 'undefined') {
          const cached = await this.withTimeout(IDB.getCachedChapter(chapterId), 2000);
          if (seq !== this._loadSeq) return null;
          if (cached && cached.content_html) ch = cached;
        }
      }

      // 1. Attempt network fetch if online with 15s timeout
      if (!ch && navigator.onLine) {
        try {
          const controller = new AbortController();
          const timer = setTimeout(() => controller.abort(), 15000);
          const res = await fetch(`/api/chapters/${encodeURIComponent(chapterId)}`, { signal: controller.signal });
          if (res.ok) {
            ch = await res.json();
            if (seq !== this._loadSeq) { clearTimeout(timer); return null; }
            if (ch && !ch.error && typeof IDB !== 'undefined') {
              IDB.saveCachedChapter(this.stampVersion(ch));
              isSaved = true;
            }
          }
          clearTimeout(timer);
        } catch (netErr) {
          console.warn('Network chapter fetch failed, attempting offline cache:', netErr);
        }
      }

      // 2. Fallback to local IndexedDB mirror & chapter cache
      if (!ch || ch.error) {
        if (typeof IDB !== 'undefined') {
          ch = await this.withTimeout(IDB.getChapter(userId, chapterId), 4000);
        }
      }
      if (seq !== this._loadSeq) return null;

      if (!ch || ch.error) {
        throw new Error('This chapter is not downloaded yet. Connect to the internet to cache it.');
      }

      this.currentChapter = ch;
      this.currentVolumeId = ch.volume_id;
      if (!isSaved && typeof IDB !== 'undefined') {
        IDB.saveCachedChapter(ch);
      }
      this.prefetchUpcomingChapters(ch);

      // Update Top Bar
      const titleEl = document.getElementById('readerChapterTitle');
      if (titleEl) {
        titleEl.innerHTML = `<strong>${this.esc(ch.novel_title)}</strong> · ${this.esc(ch.title)}`;
      }

      this.renderChapterHtml(ch);

      // Update Nav Buttons
      const prevBtn = document.getElementById('prevChapterBtn');
      const nextBtn = document.getElementById('nextChapterBtn');
      const footerPrevBtn = document.getElementById('footerPrevBtn');
      const footerNextBtn = document.getElementById('footerNextBtn');

      const setupBtn = (btn, target, isPrev = false) => {
        if (!btn) return;
        if (target) {
          btn.style.display = 'inline-flex';
          btn.onclick = () => this.loadChapter(target.id, false, false, isPrev);
          btn.title = target.title;
        } else {
          // 'important': the phone styles force these two buttons on, and a last chapter has no next one
          btn.style.setProperty('display', 'none', 'important');
        }
      };

      setupBtn(prevBtn, ch.prev_chapter, true);
      setupBtn(nextBtn, ch.next_chapter, false);
      setupBtn(footerPrevBtn, ch.prev_chapter, true);
      setupBtn(footerNextBtn, ch.next_chapter, false);

      // Update Bottom Scroll / End Tip
      const tipEl = document.getElementById('readerChapterEndTip');
      const tipText = document.getElementById('readerChapterEndTipText');
      const tipIcon = document.getElementById('tipIconDown');
      if (tipEl && tipText) {
        if (ch.next_chapter) {
          tipText.textContent = 'Scroll down for next chapter';
          if (tipIcon) tipIcon.style.display = 'inline-flex';
        } else {
          tipText.textContent = 'End of novel';
          if (tipIcon) tipIcon.style.display = 'none';
        }
      }

      // Update mobile quick sheet title and navigation buttons
      const qsPrevBtn = document.getElementById('quickSheetPrevChBtn');
      const qsNextBtn = document.getElementById('quickSheetNextChBtn');
      const qsTitle = document.getElementById('quickSheetChapterTitle');
      if (qsTitle) {
        const volNum = ch.volume_number || 1;
        const chNum = ch.chapter_index || ch.global_index || 1;
        qsTitle.textContent = `Vol. ${volNum}, Chap. ${chNum}`;
      }
      if (qsPrevBtn) {
        const hasPrev = !!ch.prev_chapter;
        qsPrevBtn.disabled = !hasPrev;
        qsPrevBtn.style.opacity = hasPrev ? '1' : '0.4';
        qsPrevBtn.style.cursor = hasPrev ? 'pointer' : 'default';
        qsPrevBtn.title = hasPrev ? (ch.prev_chapter.title || 'Previous Chapter') : 'No Previous Chapter';
      }
      if (qsNextBtn) {
        const hasNext = !!ch.next_chapter;
        qsNextBtn.disabled = !hasNext;
        qsNextBtn.style.opacity = hasNext ? '1' : '0.4';
        qsNextBtn.style.cursor = hasNext ? 'pointer' : 'default';
        qsNextBtn.title = hasNext ? (ch.next_chapter.title || 'Next Chapter') : 'No Next Chapter';
      }

      App.hideLoading();
      this.updateProgressPill();

      TTSEngine.refreshParagraphs();
      if (typeof TTSEngine.updateAudiobookModalContent === 'function') {
        TTSEngine.updateAudiobookModalContent();
      }

      // Reliable reading spot restoration
      if (scrollToBottom) {
        this.isRestoringScroll = true;
        setTimeout(() => { this.isRestoringScroll = false; }, 600);
        const performScrollBottom = () => {
          const docEl = document.documentElement;
          const bodyEl = document.body;
          const totalHeight = Math.max(docEl.scrollHeight, bodyEl ? bodyEl.scrollHeight : 0);
          const maxScroll = Math.max(0, totalHeight - window.innerHeight);

          window.scrollTo(0, maxScroll);
          if (docEl) docEl.scrollTop = maxScroll;
          if (bodyEl) bodyEl.scrollTop = maxScroll;

          const footerNav = document.getElementById('readerFooterNav');
          if (footerNav && footerNav.scrollIntoView) {
            try {
              footerNav.scrollIntoView({ block: 'end', behavior: 'instant' });
            } catch (e) {
              footerNav.scrollIntoView(false);
            }
          }
        };
        performScrollBottom();
        requestAnimationFrame(performScrollBottom);
        setTimeout(performScrollBottom, 30);
        setTimeout(performScrollBottom, 80);
        setTimeout(performScrollBottom, 180);
        setTimeout(performScrollBottom, 320);
        setTimeout(() => {
          performScrollBottom();
          this.isRestoringScroll = false;
          this.saveCurrentProgress(null, 100);
        }, 450);
      } else if (scrollToTarget && (this.targetParagraphIndex > 0 || this.targetScrollPercent > 0)) {
        this.isRestoringScroll = true;
        setTimeout(() => { this.isRestoringScroll = false; }, 600);
        const targetPid = this.targetParagraphIndex;
        const targetPct = this.targetScrollPercent;

        const performScroll = () => {
          let found = false;
          if (targetPid > 0) {
            let el = document.getElementById(`p-${targetPid}`);
            if (!el) {
              el = document.querySelector(`[data-pid="${targetPid}"]`);
            }
            if (!el) {
              const allP = document.querySelectorAll('#readerContent .reader-paragraph, #readerContent .reader-heading');
              if (allP && allP[targetPid]) {
                el = allP[targetPid];
              }
            }
            if (el) {
              this.scrollParagraphToTop(el);
              found = true;
            }
          }

          if (!found && targetPct > 0) {
            const docH = document.documentElement.scrollHeight - window.innerHeight;
            if (docH > 0) {
              window.scrollTo(0, (targetPct / 100) * docH);
            }
          }

          setTimeout(() => {
            this.isRestoringScroll = false;
            this.targetParagraphIndex = 0;
            this.targetScrollPercent = 0;
            this.saveCurrentProgress(targetPid, targetPct, false);
          }, 350);
        };

        requestAnimationFrame(() => {
          setTimeout(performScroll, 60);
        });
      } else {
        window.scrollTo(0, 0);
        if (!isTtsAdvance && (Date.now() - (this._pulledAt || 0) < 1500 || Date.now() - (this._lastWheelAt || 0) < 250)) this.holdChapterTop();
        this.saveCurrentProgress(0, 0, true);
      }

      this.renderTOC();
      return this.currentChapter;
    } catch (e) {
      // A superseded load must not paint the error screen or toast over the newer chapter
      if (seq !== this._loadSeq) return null;
      App.hideLoading();
      // A failed read-aloud advance keeps the chapter on screen so TTS can retry instead of wiping the page
      if (isTtsAdvance) return null;
      const contentEl = document.getElementById('readerContent');
      if (contentEl) {
        contentEl.innerHTML = `
          <div style="padding: 40px 20px; text-align: center; border: 1px dashed var(--border-color); border-radius: 8px; margin: 40px auto; max-width: 500px; background: var(--bg-surface);">
            <div style="margin-bottom: 14px; display: flex; justify-content: center; color: var(--accent);">
              <svg width="36" height="36" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"></path><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"></path></svg>
            </div>
            <h3 style="font-family: var(--font-sans); margin-bottom: 8px; font-size: 16px;">Chapter Not Cached Offline</h3>
            <p style="font-family: var(--font-sans); font-size: 13px; color: var(--text-muted); line-height: 1.5; margin-bottom: 18px;">
              ${this.esc(e.message || 'This chapter has not been downloaded to your device storage yet. Connect to the internet to cache it.')}
            </p>
            <button class="btn-brutal btn-brutal-accent" onclick="Reader.loadChapter(this.dataset.chapterId, true)" data-chapter-id="${this.esc(chapterId)}">Retry Loading</button>
          </div>
        `;
      }
      App.showToast('Chapter not cached offline yet');
      return null;
    }
  },

  saveCurrentProgress(pid = null, scrollPercent = null, immediate = false) {
    if (!this.currentNovel || !this.currentChapter) return;
    if (this.isRestoringScroll) return;

    if (pid === null) {
      // While read aloud is speaking, the paragraph it is on is the true position (the viewport only approximates it)
      const tts = window.TTSEngine;
      pid = (tts && tts.isPlaying && !tts.isPaused && typeof tts.getParagraphPid === 'function')
        ? tts.getParagraphPid(tts.currentIndex)
        : this.getVisibleParagraphIndex();
    }
    if (scrollPercent === null) {
      const docHeight = document.documentElement.scrollHeight - window.innerHeight;
      scrollPercent = docHeight > 0 ? Math.min(100, Math.max(0, (window.scrollY / docHeight) * 100)) : 0;
    }

    // Calculate whole-book overall percentage
    let overallPercent = 0;
    const totalCh = (this.chapterList && this.chapterList.length) ? this.chapterList.length : 1;
    let chIdx = 0;
    if (typeof this.currentChapter.global_index === 'number' && this.currentChapter.global_index >= 1) {
      chIdx = this.currentChapter.global_index - 1;
    } else {
      chIdx = (this.chapterList || []).findIndex(c => c.id === this.currentChapter.id);
      if (chIdx < 0) chIdx = 0;
    }
    const chapterScrollFrac = scrollPercent / 100;
    overallPercent = Math.min(100, Math.max(0, ((chIdx + chapterScrollFrac) / totalCh) * 100));

    const volId = this.currentVolumeId || (this.currentChapter && this.currentChapter.volume_id) || 'vol_default';

    SyncService.syncReadingProgress(
      this.currentNovel.id,
      volId,
      this.currentChapter.id,
      pid,
      scrollPercent,
      {
        chapterTitle: this.currentChapter.title || '',
        globalIndex: (this.currentChapter && this.currentChapter.global_index) || (chIdx + 1),
        totalChapters: totalCh,
        overallPercent: Math.round(overallPercent * 10) / 10
      },
      immediate
    );
  },

  flushPendingProgress() {
    if (this.scrollDebounce) {
      clearTimeout(this.scrollDebounce);
      this.scrollDebounce = null;
      this.saveCurrentProgress(null, null, true);
    }
    if (window.SyncService && typeof window.SyncService.flushPendingSync === 'function') {
      window.SyncService.flushPendingSync();
    }
  },

  async checkRemoteSync() {
    if (!navigator.onLine || !this.currentNovel || !this.currentChapter) return;
    if (window.App && window.App.currentView !== 'reader') return;
    const userId = (window.SyncService && SyncService.currentUserId) || (window.Storage && Storage.getUserId());
    if (!userId || userId === 'offline_user' || userId === 'universal_device_mirror') return;

    // Remember what was open: the user may switch books or chapters while the fetch is in flight
    const novelId = this.currentNovel.id;
    const chapterId = this.currentChapter.id;
    try {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), 6000);
      const res = await fetch(`/api/novels/${encodeURIComponent(novelId)}?user_id=${encodeURIComponent(userId)}&lite=1&have=${this._listTag || ''}`, {
        cache: 'no-store',
        signal: controller.signal
      });
      clearTimeout(timer);
      if (!res.ok) return;

      const data = await res.json();
      if (data && data.novel && this.currentNovel && this.currentNovel.id === novelId) {
        // The book was changed elsewhere: its saved chapter copies no longer count as current, and new chapters show up
        this.currentNovel.updated_at = data.novel.updated_at;
        if (data.list_tag && !data.unchanged) {
          this._listTag = data.list_tag;
          this.volumes = data.volumes || [];
          this.chapterList = data.chapters || [];
          this._tocKey = null;
          this.renderTOC();
          Quick.set('book:' + novelId, { tag: data.list_tag, volumes: data.volumes, chapters: data.chapters });
        }
      }
      if (!data || !data.progress || !data.progress.chapter_id) return;
      // Stale answer for a book/chapter that is no longer open: writing it would corrupt the new book's progress
      if (!this.currentNovel || this.currentNovel.id !== novelId) return;
      if (!this.currentChapter || this.currentChapter.id !== chapterId) return;

      const remote = data.progress;
      const remoteTime = (remote.updated_at || 0) * 1000;
      const local = Storage.getLocalProgress(this.currentNovel.id, userId);
      const localTime = (local && local.savedAt) || 0;

      if (remote.chapter_id !== this.currentChapter.id) {
        const curChIdx = (this.chapterList || []).findIndex(c => c.id === this.currentChapter.id);
        const remoteChIdx = (this.chapterList || []).findIndex(c => c.id === remote.chapter_id);

        if (curChIdx !== -1 && remoteChIdx !== -1) {
          // If local device is on a chapter further ahead in the novel, NEVER regress backward!
          if (curChIdx > remoteChIdx) {
            // Push current local position forward to cloud so remote catches up
            this.saveCurrentProgress(null, null, true);
            return;
          }
        }

        // Only switch chapter if remote is genuinely newer (by more than 4 seconds)
        if (remoteTime > (localTime + 4000)) {
          if (this.scrollDebounce) {
            clearTimeout(this.scrollDebounce);
            this.scrollDebounce = null;
          }

          Storage.saveLocalProgress(this.currentNovel.id, {
            volumeId: remote.volume_id,
            chapterId: remote.chapter_id,
            paragraphIndex: remote.paragraph_index || 0,
            scrollPercent: remote.scroll_percent || 0,
            savedAt: remoteTime
          }, userId);

          this.targetParagraphIndex = remote.paragraph_index || 0;
          this.targetScrollPercent = remote.scroll_percent || 0;
          await this.loadChapter(remote.chapter_id, true);
          if (window.App && typeof window.App.showToast === 'function') {
            window.App.showToast('Synced reading position from another device');
          }
        }
      }
    } catch (e) {
      console.warn('checkRemoteSync notice:', e);
    }
  },

  // Notes which version of the open book a freshly downloaded chapter belongs to
  stampVersion(ch) {
    const book = this.currentNovel;
    if (ch && book && book.updated_at && ch.novel_id === book.id) ch.book_version = book.updated_at;
    return ch;
  },

  isCurrentCopy(ch) {
    const book = this.currentNovel;
    return !!(ch && ch.content_html && book && book.updated_at && ch.novel_id === book.id && ch.book_version === book.updated_at);
  },

  // The chapter as saved on this device, or null when it is missing or from another version of the book.
  // Its neighbours come from the book's current chapter list: a copy may predate a newly added chapter.
  async currentCopy(chapterId) {
    const at = this.chapterList.findIndex(c => c.id === chapterId);
    if (at < 0 || typeof IDB === 'undefined') return null;
    let ch = this.chapterCache.get(chapterId);
    if (!this.isCurrentCopy(ch)) ch = await this.withTimeout(IDB.getCachedChapter(chapterId), 1000);
    if (!this.isCurrentCopy(ch)) return null;
    const near = (c) => (c ? { id: c.id, title: c.title, global_index: c.global_index } : null);
    return { ...ch, prev_chapter: near(this.chapterList[at - 1]), next_chapter: near(this.chapterList[at + 1]) };
  },

  async prefetchUpcomingChapters(ch) {
    if (!ch || !ch.next_chapter || !navigator.onLine) return;
    try {
      let cur = ch;
      for (let i = 0; i < 3; i++) {
        if (!cur || !cur.next_chapter) break;
        const nextId = cur.next_chapter.id;
        if (typeof IDB !== 'undefined') {
          const cached = await IDB.getCachedChapter(nextId);
          if (this.isCurrentCopy(cached)) {
            cur = cached;
            continue;
          }
        }
        const res = await fetch(`/api/chapters/${encodeURIComponent(nextId)}`);
        if (res.ok) {
          const nextCh = await res.json();
          if (nextCh && !nextCh.error && typeof IDB !== 'undefined') {
            await IDB.saveCachedChapter(this.stampVersion(nextCh));
          }
          cur = nextCh;
        } else {
          break;
        }
      }
    } catch {}
  },

  async loadNextChapter(isTtsAdvance = false) {
    if (this.currentChapter && this.currentChapter.next_chapter) {
      // Moving on to the next chapter counts the current one as finished (reading stats, device only)
      if (window.ReadingStats) window.ReadingStats.chapterFinished();
      return await this.loadChapter(this.currentChapter.next_chapter.id, false, isTtsAdvance);
    }
    return null;
  },

  async loadPrevChapter(isTtsAdvance = false, scrollToBottom = true) {
    if (this.currentChapter && this.currentChapter.prev_chapter) {
      return await this.loadChapter(this.currentChapter.prev_chapter.id, false, isTtsAdvance, scrollToBottom);
    }
    return null;
  },

  // Builds the chapter list once per book (3,000+ rows), then only moves the highlight on chapter change
  renderTOC() {
    const listEl = document.getElementById('tocList');
    if (!listEl) return;
    const novelId = this.currentNovel ? this.currentNovel.id : '';
    const key = `${novelId}|${this.chapterList.length}|${this.volumes.length}`;

    if (this._tocKey !== key) {
      this._tocKey = key;
      const volMap = new Map();
      this.volumes.forEach(v => volMap.set(v.id, { volume: v, chapters: [] }));
      this.chapterList.forEach(c => {
        let group = volMap.get(c.volume_id);
        if (!group) {
          if (!volMap.has('misc')) volMap.set('misc', { volume: { title: 'Chapters' }, chapters: [] });
          group = volMap.get('misc');
        }
        group.chapters.push(c);
      });

      const parts = [];
      const titles = [];
      volMap.forEach(group => {
        if (!group.chapters.length) return;
        parts.push(`<li class="toc-volume-header">${this.esc(group.volume.title)}</li>`);
        group.chapters.forEach(c => {
          const words = c.word_count ? `<span class="toc-item-words">${Number(c.word_count).toLocaleString()} words</span>` : '';
          parts.push(`<li class="toc-item" data-id="${this.esc(c.id)}"><span class="toc-chapter-title">${this.esc(c.title)}</span>${words}</li>`);
          titles.push(String(c.title || '').toLowerCase());
        });
      });
      listEl.innerHTML = parts.join('');
      this._tocItems = Array.from(listEl.querySelectorAll('.toc-item'));
      this._tocTitles = titles;
      this._tocActive = null;

      if (!listEl._tocBound) {
        listEl._tocBound = true;
        listEl.addEventListener('click', (e) => {
          const item = e.target.closest('.toc-item');
          if (!item) return;
          this.loadChapter(item.getAttribute('data-id'), false);
          App.closeMasterPanel();
        });
      }
      const searchInput = document.getElementById('tocSearchInput');
      if (searchInput && searchInput.value) this.filterTOC(searchInput.value);
    }
    this.markActiveTOC();
  },

  markActiveTOC() {
    const id = this.currentChapter ? this.currentChapter.id : null;
    if (this._tocActive && this._tocActive.getAttribute('data-id') === id) return this._tocActive;
    if (this._tocActive) this._tocActive.classList.remove('active');
    this._tocActive = null;
    if (!id || !this._tocItems) return null;
    const idx = this.chapterList.findIndex(c => c.id === id);
    let item = idx >= 0 ? this._tocItems[idx] : null;
    if (!item || item.getAttribute('data-id') !== id) {
      item = this._tocItems.find(it => it.getAttribute('data-id') === id) || null;
    }
    if (item) item.classList.add('active');
    this._tocActive = item;
    return item;
  },

  centerActiveChapterInTOC() {
    const listEl = document.getElementById('tocList');
    if (!listEl) return;
    if (!this._tocItems || !listEl.firstChild) this.renderTOC();

    // Clear an old search so the whole list shows
    const searchInput = document.getElementById('tocSearchInput');
    if (searchInput && searchInput.value) {
      searchInput.value = '';
      this.filterTOC('');
    }

    const item = this.markActiveTOC();
    if (!item) return;
    // One instant jump in the next frame (the panel must be laid out first); no smooth scroll, no repeats
    cancelAnimationFrame(this._tocCenterRaf || 0);
    this._tocCenterRaf = requestAnimationFrame(() => {
      const body = document.querySelector('.master-panel-body');
      if (!body) return;
      const bodyRect = body.getBoundingClientRect();
      const itemRect = item.getBoundingClientRect();
      body.scrollTop += itemRect.top - bodyRect.top - (body.clientHeight / 2) + (itemRect.height / 2);
    });
  },

  filterTOC(query) {
    if (!this._tocItems) return;
    clearTimeout(this._tocFilterTimer);
    const run = () => {
      const q = String(query || '').trim().toLowerCase();
      const items = this._tocItems;
      const titles = this._tocTitles || [];
      const list = document.getElementById('tocList');
      if (list) list.classList.toggle('toc-filtered', !!q);
      for (let i = 0; i < items.length; i++) {
        const show = !q || titles[i].includes(q);
        if (items[i].hidden === show) items[i].hidden = !show;
      }
    };
    // Typing waits a moment so each key press does not touch 3,000 rows
    if (query) this._tocFilterTimer = setTimeout(run, 90); else run();
  },

  // Fetches a chapter ahead of time (memory + IndexedDB) so read-aloud can cross into it without waiting on the network
  async preloadChapter(chapterId) {
    if (!chapterId) return null;
    const hit = this.chapterCache.get(chapterId);
    if (hit) return hit;
    let ch = null;
    if (typeof IDB !== 'undefined') {
      const cached = await this.withTimeout(IDB.getCachedChapter(chapterId), 2000);
      if (cached && cached.content_html) ch = cached;
    }
    if (!ch && navigator.onLine) {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), 20000);
      try {
        const res = await fetch(`/api/chapters/${encodeURIComponent(chapterId)}`, { signal: controller.signal });
        if (res.ok) {
          const fetched = await res.json();
          if (fetched && !fetched.error) {
            ch = fetched;
            if (typeof IDB !== 'undefined') IDB.saveCachedChapter(this.stampVersion(ch));
          }
        }
      } finally {
        clearTimeout(timer);
      }
    }
    if (ch) {
      this.chapterCache.set(chapterId, ch);
      // Keep only the few chapters nearest the reader
      while (this.chapterCache.size > 4) {
        this.chapterCache.delete(this.chapterCache.keys().next().value);
      }
    }
    return ch;
  },

  // The text read-aloud will speak for the first paragraphs of a chapter, exactly as renderChapterHtml lays them out
  getSpeakableTexts(ch, limit = 3) {
    const div = document.createElement('div');
    div.innerHTML = this.buildChapterHtml(ch);
    const texts = [];
    for (const el of div.querySelectorAll('.reader-paragraph, .reader-heading')) {
      el.querySelectorAll('br').forEach(br => br.replaceWith('\n'));
      const text = el.textContent.trim();
      // Read aloud skips a line with no words ("…"), so the chapter hand-off must too
      const speakable = window.TTSEngine && typeof window.TTSEngine.isSpeakable === 'function'
        ? window.TTSEngine.isSpeakable(text) : !!text;
      if (speakable) texts.push(text);
      if (texts.length >= limit) break;
    }
    return texts;
  },

  renderChapterHtml(ch) {
    if (!ch) return;
    const contentEl = document.getElementById('readerContent');
    if (!contentEl) return;
    contentEl.innerHTML = this.buildChapterHtml(ch);

    if (window.ReaderSettings && window.ReaderSettings.bionic_reading) {
      this.applyBionicToContent(contentEl);
    }
  },

  // "Chapter 3: Julien D. Evenus [2]" and "Chapter 3: Julien D. Evenus" are the same heading as far
  // as the top of a chapter is concerned: scrapers tack a page or part marker onto a running header.
  normalizeHeadingText(text) {
    return (text || '')
      .toLowerCase()
      .replace(/[\[\(\{]\s*(?:pt\.?|part|page|p\.?)?\s*\d+\s*[\]\)\}]\s*$/, '')
      .replace(/[\s\-\u2013\u2014_:,.]+(?:pt\.?|part|page)\s*\d+\s*$/, '')
      .replace(/[^a-z0-9]/g, '');
  },

  // True when two heading-ish strings name the same chapter. Short strings must match exactly,
  // so a heading like "I" never swallows a title that merely starts with it.
  headingMatchesTitle(headingText, titleText) {
    const a = this.normalizeHeadingText(headingText);
    const b = this.normalizeHeadingText(titleText);
    if (!a || !b) return false;
    if (a === b) return true;
    const shorter = a.length < b.length ? a : b;
    const longer = a.length < b.length ? b : a;
    return shorter.length >= 8 && longer.includes(shorter);
  },

  buildChapterHtml(ch) {
    let cleanContentHtml = ch.content_html || '';
    cleanContentHtml = cleanContentHtml
      .replace(/(&nbsp;|&#160;|&#xa0;|\u00a0|[\u2000-\u200b\u3000])/g, ' ')
      .replace(/\s+style=(["\'])[^"\']*\1/gi, '')
      .replace(/([^\s>])\s{2,}([^\s<])/g, '$1 $2');

    // Parse the whole chapter, not a 800-character slice: a book can carry the running header twice
    // (one file per page), and the old check only ever looked at the very first block.
    const contentDiv = document.createElement('div');
    contentDiv.innerHTML = cleanContentHtml;

    const blocks = Array.from(contentDiv.children).slice(0, 6);
    let titleAlreadyInContent = false;
    for (const el of blocks) {
      const isHeading = /^H[1-6]$/.test(el.tagName) || el.classList.contains('reader-heading');
      if (!this.headingMatchesTitle(el.textContent, ch.title)) continue;
      if (!titleAlreadyInContent) {
        titleAlreadyInContent = true;   // the first one stays and becomes the chapter's title
      } else if (isHeading) {
        el.remove();                    // any repeat of it is a running header, not content
      }
    }

    const headingHtml = titleAlreadyInContent ? '' : `<h1 class="reader-heading">${this.esc(ch.title)}</h1>`;

    return `
      <div class="chapter-separator-banner">
        ${this.esc(ch.volume_title || ch.novel_title)}
      </div>
      ${headingHtml}
      ${contentDiv.innerHTML}
    `;
  },

  applyBionicToContent(container) {
    if (!container) return;
    const walker = document.createTreeWalker(
      container,
      NodeFilter.SHOW_TEXT,
      {
        acceptNode(node) {
          const parent = node.parentElement;
          if (!parent) return NodeFilter.FILTER_REJECT;
          const tag = parent.tagName.toLowerCase();
          if (['script', 'style', 'code', 'pre', 'svg'].includes(tag)) {
            return NodeFilter.FILTER_REJECT;
          }
          if (parent.closest('.chapter-separator-banner, .overscroll-indicator, .reader-chapter-end-tip')) {
            return NodeFilter.FILTER_REJECT;
          }
          if (!node.nodeValue || !node.nodeValue.trim()) {
            return NodeFilter.FILTER_SKIP;
          }
          return NodeFilter.FILTER_ACCEPT;
        }
      }
    );

    const textNodes = [];
    while (walker.nextNode()) {
      textNodes.push(walker.currentNode);
    }

    for (const textNode of textNodes) {
      const text = textNode.nodeValue;
      const bionicHtml = text.replace(/([a-zA-Z0-9\u00C0-\u024F\u1E00-\u1EFF]+(?:['’][a-zA-Z0-9\u00C0-\u024F\u1E00-\u1EFF]+)*)/g, (word) => {
        const len = word.length;
        if (len === 1) {
          return `<b class="bionic-fixation">${word}</b>`;
        }
        const fixLen = len <= 3 ? 1 : (len <= 6 ? 2 : Math.ceil(len * 0.45));
        return `<b class="bionic-fixation">${word.slice(0, fixLen)}</b>${word.slice(fixLen)}`;
      });

      if (bionicHtml !== text) {
        const parent = textNode.parentElement;
        const isItalic = parent && (
          ['em', 'i', 'cite', 'dfn'].includes(parent.tagName.toLowerCase()) ||
          parent.closest('em, i, cite, dfn, .italic') !== null ||
          (window.getComputedStyle && window.getComputedStyle(parent).fontStyle === 'italic')
        );

        const span = document.createElement('span');
        span.className = 'bionic-fragment';
        if (isItalic) {
          span.style.fontStyle = 'italic';
        }
        span.innerHTML = bionicHtml;
        textNode.parentNode.replaceChild(span, textNode);
      }
    }
  },

  toggleBionicReading(enabled) {
    if (typeof enabled === 'boolean') {
      window.ReaderSettings.bionic_reading = enabled;
    } else {
      window.ReaderSettings.bionic_reading = !window.ReaderSettings.bionic_reading;
    }
    const isBionic = !!window.ReaderSettings.bionic_reading;
    if (window.Storage) {
      window.Storage.saveSettings(window.ReaderSettings);
    }

    // Synchronize quick sheet button & status indicator
    const qsBtn = document.getElementById('quickSheetBionicBtn');
    const qsStatus = document.getElementById('quickSheetBionicStatus');
    if (qsBtn) {
      qsBtn.classList.toggle('active', isBionic);
      qsBtn.setAttribute('aria-pressed', isBionic ? 'true' : 'false');
    }
    if (qsStatus) {
      qsStatus.textContent = isBionic ? 'ON' : 'OFF';
    }

    // Synchronize master panel choice buttons
    const stdBtn = document.getElementById('panelModeStandardBtn');
    const bionicBtn = document.getElementById('panelModeBionicBtn');
    if (stdBtn) stdBtn.classList.toggle('selected', !isBionic);
    if (bionicBtn) bionicBtn.classList.toggle('selected', isBionic);

    // Synchronize checkboxes
    const qsToggle = document.getElementById('quickSheetBionicToggle');
    if (qsToggle) qsToggle.checked = isBionic;
    const panelToggle = document.getElementById('panelBionicToggle');
    if (panelToggle) panelToggle.checked = isBionic;

    const bionicSizeGroup = document.getElementById('bionicFixationSizeGroup');
    if (bionicSizeGroup) {
      bionicSizeGroup.style.display = isBionic ? 'block' : 'none';
    }
    const sliderRow = document.getElementById('quickBionicSliderRow');
    if (sliderRow) {
      sliderRow.style.display = isBionic ? '' : 'none';
    }
    this.applyBionicSettings();

    if (this.currentChapter && document.getElementById('readerView').style.display !== 'none') {
      this.keepLineWhile(() => this.renderChapterHtml(this.currentChapter));
      if (window.TTS && window.TTS.refreshParagraphs) {
        window.TTS.refreshParagraphs();
      }
    }
  },

  applyBionicSettings() {
    const s = (window.ReaderSettings && parseFloat(window.ReaderSettings.bionic_size)) || 1.2;
    const clamped = Math.max(1.0, Math.min(2.0, Math.round(s * 100) / 100));
    const weight = clamped >= 1.5 ? 900 : (clamped >= 1.3 ? 850 : (clamped >= 1.1 ? 800 : 700));
    document.documentElement.style.setProperty('--bionic-fixation-scale', `${clamped}em`);
    document.documentElement.style.setProperty('--bionic-fixation-weight', `${weight}`);

    const sizeText = `${clamped % 1 === 0 ? clamped.toFixed(1) : (Math.round(clamped * 10) === clamped * 10 ? clamped.toFixed(1) : clamped.toFixed(2))}x`;

    const bionicSlider = document.getElementById('quickSheetBionicSlider');
    if (bionicSlider && Math.abs(parseFloat(bionicSlider.value) - clamped) > 0.01) {
      bionicSlider.value = clamped;
    }

    const qsVal = document.getElementById('qsBionicSizeVal');
    if (qsVal) qsVal.textContent = sizeText;

    const panelVal = document.getElementById('bionicFixationSizeVal');
    if (panelVal) {
      const desc = clamped <= 1.05 ? 'Subtle' : (clamped <= 1.3 ? 'Medium' : (clamped <= 1.6 ? 'Bold' : 'Max'));
      panelVal.textContent = `${desc} (${sizeText})`;
    }

    document.querySelectorAll('.bionic-size-choice-btn').forEach(btn => {
      const btnSize = parseFloat(btn.getAttribute('data-bionic-size'));
      btn.classList.toggle('selected', Math.abs(btnSize - clamped) < 0.06);
    });
  },

  setBionicFixationSize(scale) {
    let s = parseFloat(scale);
    if (isNaN(s)) s = 1.2;
    s = Math.max(1.0, Math.min(2.0, Math.round(s * 100) / 100));

    if (!window.ReaderSettings) window.ReaderSettings = {};
    window.ReaderSettings.bionic_size = s;

    this.keepLineWhile(() => this.applyBionicSettings());

    // If Bionic reading is currently OFF, turn it ON automatically when user adjusts fixation size!
    if (!window.ReaderSettings.bionic_reading) {
      this.toggleBionicReading(true);
    } else if (window.Storage) {
      window.Storage.saveSettings(window.ReaderSettings);
    }
  },

  stepBionicFixationSize(delta) {
    const cur = (window.ReaderSettings && parseFloat(window.ReaderSettings.bionic_size)) || 1.2;
    const d = typeof delta === 'number' ? delta : 0.05;
    this.setBionicFixationSize(cur + d);
  }
};

window.Reader = Reader;
