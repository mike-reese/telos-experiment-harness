// The interface section of an arm's run page: one frame for each view the arm's environment and
// system declare, one event stream for each writer that has a view, and the replay bar. The
// page keeps every line of each stream, apart. A view gets two messages only: `reset`, and
// `lines` with lines of its own writer in the order the container wrote them; it never gets the
// other writer's lines. The bar runs over time, and one moment spans both streams: a position
// is a moment, and each frame gets its own writer's lines whose envelope `time` is at or before
// it. A line with no readable `time` takes the time of the line before it in its own stream.
// The page reads nothing of a line but its `time`.
(function () {
  "use strict";
  var section = document.getElementById("interface");
  if (!section) return;
  var bar = section.querySelector('[data-part="replay"]');
  var slider = bar.querySelector('[data-action="seek"]');
  var speed = bar.querySelector('[data-action="speed"]');
  var play = bar.querySelector('[data-action="play"]');
  var live = bar.querySelector('[data-action="live"]');
  var momentText = bar.querySelector('[data-part="moment"]');
  var countText = bar.querySelector('[data-part="count"]');
  var modeText = bar.querySelector('[data-part="mode"]');

  // One stream for each writer that has a view, in the order of its first frame.
  var streams = [];
  Array.prototype.forEach.call(section.querySelectorAll("iframe[data-lines]"), function (frame) {
    var url = frame.getAttribute("data-lines");
    var stream = streams.filter(function (s) { return s.url === url; })[0];
    if (!stream) {
      stream = {
        url: url,
        writer: frame.closest("[data-writer]").getAttribute("data-writer"),
        frames: [],
        lines: [],          // every line of this writer, in order
        times: [],          // the moment of each line, in ms
        ordered: true,      // each line's moment is at or after the moment of the line before
        newest: -Infinity,  // the latest readable moment of this writer
        sent: 0,            // its frames hold lines[0..sent), or -1 when that is not a prefix
        held: 0,            // the count of lines its frames hold
        ended: false
      };
      streams.push(stream);
    }
    stream.frames.push(frame);
    frame.addEventListener("load", function () { load(stream, frame); });
  });

  var first = Infinity;      // the earliest readable moment of any stream
  var newest = -Infinity;    // the latest readable moment of any stream
  var moment = Infinity;     // every frame holds its writer's lines at or before this moment
  var mode = "live";         // "live", "paused", or "playing"
  var playFrom = 0, playWall = 0, playTimer = null;
  var seekTo = null, seekTimer = null;
  var flushing = false;

  function ended() { return streams.every(function (s) { return s.ended; }); }

  function timeOf(line) {
    var record;
    try { record = JSON.parse(line); } catch (error) { return NaN; }
    if (!record || typeof record.time !== "string") return NaN;
    // A browser's clock reads milliseconds; a longer fraction is cut to three digits.
    return Date.parse(record.time.replace(/(\.\d{3})\d+/, "$1"));
  }

  function post(frame, message) {
    if (frame.contentWindow) frame.contentWindow.postMessage(message, "*");
  }
  function toFrames(stream, message) {
    stream.frames.forEach(function (frame) { post(frame, message); });
  }

  // The count of a stream's first lines at or before a moment, when its moments are in order.
  function countAt(stream, when) {
    var low = 0, high = stream.lines.length;
    while (low < high) {
      var middle = (low + high) >> 1;
      if (stream.times[middle] <= when) low = middle + 1; else high = middle;
    }
    return low;
  }

  // A stream's lines at or before a moment, in order, and whether they are its first lines.
  function linesAt(stream, when) {
    if (when >= stream.newest) return { prefix: true, count: stream.lines.length };
    if (stream.ordered) return { prefix: true, count: countAt(stream, when) };
    return { prefix: false, lines: stream.lines.filter(function (_, i) {
      return stream.times[i] <= when;
    }) };
  }
  function chosen(stream, at) { return at.prefix ? stream.lines.slice(0, at.count) : at.lines; }

  // Move every frame to a moment. Forward over a stream's first lines, send its new lines only;
  // otherwise, or when `fresh`, send `reset` and then every line of the stream up to the moment.
  function show(when, fresh) {
    streams.forEach(function (stream) {
      var at = linesAt(stream, when);
      if (at.prefix && !fresh && stream.sent >= 0 && at.count >= stream.sent) {
        if (at.count > stream.sent) {
          toFrames(stream, { kind: "lines", lines: stream.lines.slice(stream.sent, at.count) });
        }
      } else {
        toFrames(stream, { kind: "reset" });
        var some = chosen(stream, at);
        if (some.length) toFrames(stream, { kind: "lines", lines: some });
      }
      stream.sent = at.prefix ? at.count : -1;
      stream.held = at.prefix ? at.count : at.lines.length;
    });
    moment = when;
  }

  // A frame that loads, or loads again, gets `reset` and its writer's lines up to the moment.
  function load(stream, frame) {
    post(frame, { kind: "reset" });
    var some = chosen(stream, linesAt(stream, moment));
    if (some.length) post(frame, { kind: "lines", lines: some });
  }

  function draw() {
    var readable = isFinite(first) && isFinite(newest);
    var total = streams.reduce(function (sum, s) { return sum + s.lines.length; }, 0);
    slider.disabled = !readable;
    if (readable) {
      var at = seekTo !== null ? seekTo : Math.min(Math.max(moment, first), newest);
      slider.min = String(first);
      slider.max = String(newest);
      if (seekTo === null) slider.value = String(at);
      momentText.textContent = new Date(at).toISOString() +
        " (+" + ((at - first) / 1000).toFixed(1) + " s)";
    } else {
      momentText.textContent = total ? "no readable time" : "no line yet";
    }
    countText.textContent = streams.map(function (s) {
      return s.writer + ": " + s.held + " of " + s.lines.length + " lines";
    }).join("; ");
    modeText.textContent = mode === "live" && ended() ? "ended" : mode;
    play.textContent = mode === "playing" ? "Pause" : "Play";
  }

  // New lines arrive in bursts; the frames get them in one message per burst.
  function flush() {
    flushing = false;
    if (mode === "live") show(Infinity, false);
    draw();
  }

  function arrive(stream, line) {
    var when = timeOf(line);
    var times = stream.times;
    if (isNaN(when)) when = times.length ? times[times.length - 1] : -Infinity;
    if (times.length && when < times[times.length - 1]) stream.ordered = false;
    stream.lines.push(line);
    times.push(when);
    if (isFinite(when)) {
      stream.newest = Math.max(stream.newest, when);
      first = Math.min(first, when);
      newest = Math.max(newest, when);
    }
    if (!flushing) {
      flushing = true;
      setTimeout(flush, 0);
    }
  }

  function halt() {
    clearTimeout(playTimer);
    playTimer = null;
  }

  // Play moves the moment at the chosen speed of the lines' own time. At the newest line it
  // follows the streams while the run lasts, and stops at the end of a finished one.
  function tick() {
    playTimer = null;
    if (mode !== "playing") return;
    var when = playFrom + (performance.now() - playWall) * Number(speed.value);
    if (when >= newest) {
      var done = ended();
      mode = done ? "paused" : "live";
      show(done ? newest : Infinity, false);
      draw();
      return;
    }
    show(when, false);
    draw();
    playTimer = setTimeout(tick, 100);
  }

  play.addEventListener("click", function () {
    if (mode === "playing") {
      halt();
      mode = "paused";
      draw();
      return;
    }
    if (!isFinite(first)) return;
    if (mode === "live" || moment >= newest) show(first, true); // from the start again
    mode = "playing";
    playFrom = moment;
    playWall = performance.now();
    tick();
  });

  speed.addEventListener("change", function () {
    if (mode !== "playing") return;
    playFrom = moment;
    playWall = performance.now();
  });

  live.addEventListener("click", function () {
    halt();
    mode = "live";
    show(Infinity, false);
    draw();
  });

  // A move of the slider sends `reset` and then the lines up to the new moment, once the
  // hand rests for a tenth of a second.
  slider.addEventListener("input", function () {
    halt();
    mode = "paused";
    seekTo = Number(slider.value);
    clearTimeout(seekTimer);
    seekTimer = setTimeout(function () {
      var when = seekTo;
      seekTo = null;
      show(when, true);
      draw();
    }, 100);
    draw();
  });

  streams.forEach(function (stream) {
    var source = new EventSource(stream.url);
    source.onmessage = function (event) { arrive(stream, event.data); };
    source.addEventListener("end", function () {
      stream.ended = true;
      source.close();
      draw();
    });
  });
  draw();
})();
