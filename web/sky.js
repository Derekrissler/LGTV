/* The sky behind both screens: its colours follow the real time of day and the
   weather outside. Written for the TV's older browser engine (Chromium 68), so
   no optional chaining, no newer CSS functions. */
(function () {
  var PAL = {
    night: { top: [13, 15, 51], mid: [29, 26, 77], bot: [59, 36, 99], disc: [244, 239, 224] },
    dawn: { top: [51, 64, 125], mid: [229, 138, 138], bot: [255, 207, 154], disc: [255, 241, 201] },
    day: { top: [47, 127, 214], mid: [107, 182, 238], bot: [207, 234, 247], disc: [255, 246, 214] },
    dusk: { top: [42, 36, 102], mid: [200, 67, 122], bot: [255, 154, 74], disc: [255, 210, 122] }
  };

  function lerp(a, b, t) { return a + (b - a) * t; }
  function mix(a, b, t) { return [lerp(a[0], b[0], t), lerp(a[1], b[1], t), lerp(a[2], b[2], t)]; }
  function mixPal(a, b, t) {
    return { top: mix(a.top, b.top, t), mid: mix(a.mid, b.mid, t), bot: mix(a.bot, b.bot, t), disc: mix(a.disc, b.disc, t) };
  }
  function rgb(c) { return 'rgb(' + Math.round(c[0]) + ',' + Math.round(c[1]) + ',' + Math.round(c[2]) + ')'; }
  function rgba(c, a) { return 'rgba(' + Math.round(c[0]) + ',' + Math.round(c[1]) + ',' + Math.round(c[2]) + ',' + a + ')'; }
  function lum(c) { return (0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]) / 255; }
  function hours(d) { return d.getHours() + d.getMinutes() / 60 + d.getSeconds() / 3600; }
  function hoursOf(iso, fallback) {
    if (!iso) return fallback;
    var m = /T(\d\d):(\d\d)/.exec(iso);
    return m ? (+m[1]) + (+m[2]) / 60 : fallback;
  }

  /* Palette and sun/moon position for an hour of the day (0-24). */
  function compute(t, sr, ss, cloud) {
    var p, light; // light: 0 = full night, 1 = full day
    if (t < sr - 1 || t >= ss + 0.9) { p = PAL.night; light = 0; }
    else if (t < sr) { p = mixPal(PAL.night, PAL.dawn, t - (sr - 1)); light = 0.25 * (t - (sr - 1)); }
    else if (t < sr + 1) { p = mixPal(PAL.dawn, PAL.day, t - sr); light = 0.25 + 0.75 * (t - sr); }
    else if (t < ss - 1) { p = PAL.day; light = 1; }
    else if (t < ss) { p = mixPal(PAL.day, PAL.dusk, t - (ss - 1)); light = 1 - 0.6 * (t - (ss - 1)); }
    else { p = mixPal(PAL.dusk, PAL.night, (t - ss) / 0.9); light = 0.4 * (1 - (t - ss) / 0.9); }

    // Overcast skies lose their colour.
    var c = Math.max(0, Math.min(1, (cloud || 0) / 100)) * 0.5;
    var grey = mix([30, 33, 52], [150, 160, 176], light);
    p = { top: mix(p.top, grey, c), mid: mix(p.mid, grey, c), bot: mix(p.bot, mix(grey, [255, 255, 255], 0.15 * light), c * 0.8), disc: p.disc };

    var isDay = t >= sr && t < ss, f;
    if (isDay) f = (t - sr) / (ss - sr);
    else { var nightLen = 24 - ss + sr; f = (t >= ss ? t - ss : t + 24 - ss) / nightLen; }
    return { pal: p, light: light, isDay: isDay, f: f };
  }

  function Sky(root, opts) {
    opts = opts || {};
    this.root = root;
    this.fixedDisc = !!opts.fixedDisc; // the phone keeps the disc still: it is the talk button
    this.weather = {};
    this.el = document.createElement('div');
    this.el.className = 'sky';
    this.el.innerHTML = '<div class="sky-stars"></div><div class="sky-disc"></div>' +
      '<div class="sky-clouds"><i></i><i></i><i></i></div><div class="sky-fall"></div>';
    root.insertBefore(this.el, root.firstChild);
    this.stars = this.el.querySelector('.sky-stars');
    this.disc = opts.disc || this.el.querySelector('.sky-disc');
    if (opts.disc) this.el.querySelector('.sky-disc').style.display = 'none';
    this.clouds = this.el.querySelector('.sky-clouds');
    this.fall = this.el.querySelector('.sky-fall');
    var s = '';
    for (var i = 0; i < 46; i++) {
      var size = (i % 5 === 0) ? 3 : 2;
      s += '<b style="left:' + ((i * 37 + 11) % 100) + '%;top:' + ((i * 53 + 7) % 62) + '%;width:' + size + 'px;height:' + size + 'px;opacity:' + (0.35 + (i % 4) * 0.2) + '"></b>';
    }
    this.stars.innerHTML = s;
    this.update();
    var self = this;
    setInterval(function () { self.update(); }, 30000);
  }

  Sky.prototype.setWeather = function (w) { this.weather = w || {}; this.update(); };

  Sky.prototype.update = function (now) {
    now = now || this.fakeNow || new Date();
    var w = this.weather;
    var sr = hoursOf(w.sunrise, 7), ss = hoursOf(w.sunset, 17.5);
    var st = compute(hours(now), sr, ss, w.cloud);
    var p = st.pal, r = this.root.style;
    var dark = lum(p.mid) < 0.52;
    var ink = dark ? [255, 248, 234] : [19, 26, 58];
    r.setProperty('--sky-top', rgb(p.top));
    r.setProperty('--sky-mid', rgb(p.mid));
    r.setProperty('--sky-bot', rgb(p.bot));
    r.setProperty('--ink', rgb(ink));
    r.setProperty('--ink-soft', rgba(ink, 0.72));
    r.setProperty('--ink-faint', rgba(ink, 0.16));
    r.setProperty('--plate', dark ? 'rgba(255,255,255,0.13)' : 'rgba(255,255,255,0.42)');
    r.setProperty('--plate-strong', dark ? 'rgba(255,255,255,0.24)' : 'rgba(255,255,255,0.72)');
    r.setProperty('--disc', rgb(p.disc));
    r.setProperty('--disc-glow', rgba(p.disc, st.isDay ? 0.34 : 0.16));
    r.setProperty('--light', st.light.toFixed(3));
    this.root.setAttribute('data-sky', dark ? 'dark' : 'light');
    this.root.setAttribute('data-disc', st.isDay ? 'sun' : 'moon');
    this.stars.style.opacity = Math.max(0, 1 - st.light * 2.2) * (1 - (w.cloud || 0) / 130);
    if (!this.fixedDisc) {
      // The arc starts right of the clock and stays below the date and weather line.
      this.disc.style.left = (37 + 53 * st.f) + '%';
      this.disc.style.top = (68 - Math.sin(Math.PI * st.f) * 40) + '%';
    }
    this.clouds.style.opacity = Math.min(0.85, (w.cloud || 0) / 100 * 0.8);
    this.setFall(w.code);
    this.state = st;
    if (this.onupdate) this.onupdate(st);
  };

  /* Rain or snow, from the weather code (WMO codes, as Open-Meteo reports them). */
  Sky.prototype.setFall = function (code) {
    var kind = '';
    if ((code >= 71 && code <= 77) || code === 85 || code === 86) kind = 'snow';
    else if ((code >= 51 && code <= 67) || (code >= 80 && code <= 82) || code >= 95) kind = 'rain';
    if (kind === this.fallKind) return;
    this.fallKind = kind;
    var s = '';
    if (kind) {
      for (var i = 0; i < 34; i++) {
        s += '<u class="' + kind + '" style="left:' + ((i * 29 + 5) % 100) + '%;animation-duration:' +
          (kind === 'snow' ? 9 + (i % 7) : 0.9 + (i % 5) * 0.12) + 's;animation-delay:-' + ((i * 1.7) % 9) + 's"></u>';
      }
    }
    this.fall.innerHTML = s;
  };

  Sky.describe = function (code) {
    if (code === 0) return 'clear';
    if (code === 1) return 'mostly clear';
    if (code === 2) return 'partly cloudy';
    if (code === 3) return 'cloudy';
    if (code === 45 || code === 48) return 'foggy';
    if (code >= 51 && code <= 57) return 'drizzling';
    if (code >= 61 && code <= 67) return 'raining';
    if (code >= 71 && code <= 77) return 'snowing';
    if (code >= 80 && code <= 82) return 'showers';
    if (code === 85 || code === 86) return 'snow showers';
    if (code >= 95) return 'stormy';
    return '';
  };

  window.Sky = Sky;
})();
