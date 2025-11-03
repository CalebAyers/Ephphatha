// src/PlaylistPlayer.jsx
import React from "react";

/**
 * A sequential video playlist player that:
 * - Plays each video fully (advances ONLY on `ended`)
 * - Invisibly preloads the next video for seamless transitions
 * - Blocks seeking ahead and playback-speed changes
 * - Works with presigned S3 URLs (set crossOrigin + ensure CORS on the bucket)
 *
 * Added:
 * - Picture-in-Picture (PiP) support (standard + Safari webkit fallback)
 * - Imperative API via ref: { togglePiP, exitPiP, isPipSupported, isPipActive, getVideo }
 * - Optional built-in PiP button: showPipButton (defaults false)
 */
const PlaylistPlayer = React.forwardRef(function PlaylistPlayer(
  {
    urls,
    autoStart = true,
    preloadThreshold = 5,
    showPipButton = false,
    onPipChange, // optional (active:boolean)=>void
  },
  ref
) {
  // Internal, stateful queue. We only add to this, never re-create it.
  const [internalQueue, setInternalQueue] = React.useState([]);
  const [isPlaying, setIsPlaying] = React.useState(false);

  const videoRef = React.useRef(null);
  const preloaderRef = React.useRef(null);
  const maxSeenRef = React.useRef(0);
  const nextReadyRef = React.useRef(false);

  // PiP state
  const [pipSupported, setPipSupported] = React.useState(false);
  const [pipActive, setPipActive] = React.useState(false);

  // When the parent `urls` prop changes, add any new URLs to our internal queue.
  React.useEffect(() => {
    if (urls && urls.length > 0) {
      setInternalQueue((q) => {
        const newUrls = urls.slice(q.length);
        return [...q, ...newUrls];
      });
    }
  }, [urls]);

  // Core playback logic
  React.useEffect(() => {
    const v = videoRef.current;
    if (!v || isPlaying || internalQueue.length === 0) return;

    // reset guards & state for this item
    maxSeenRef.current = 0;
    nextReadyRef.current = false;

    // set current source and start when ready
    const currentUrl = internalQueue[0];
    v.crossOrigin = "anonymous";
    v.src = currentUrl;
    v.load?.();

    const onCanPlay = async () => {
      if (!autoStart) return;
      try {
        await v.play();
        setIsPlaying(true);
      } catch {
        // user gesture may be required
      }
    };
    v.addEventListener("canplay", onCanPlay, { once: true });
    return () => v.removeEventListener("canplay", onCanPlay);
  }, [internalQueue, isPlaying, autoStart]);

  // ---- PiP wiring ----
  React.useEffect(() => {
    const v = videoRef.current;
    if (!v) return;

    const standard = "pictureInPictureEnabled" in document && !!document.pictureInPictureEnabled;
    const safari = !!(v.webkitSupportsPresentationMode && typeof v.webkitSetPresentationMode === "function");
    setPipSupported(standard || safari);

    const onEnter = () => {
      setPipActive(true);
      onPipChange?.(true);
    };
    const onLeave = () => {
      setPipActive(false);
      onPipChange?.(false);
    };

    v.addEventListener("enterpictureinpicture", onEnter);
    v.addEventListener("leavepictureinpicture", onLeave);

    const onWebkitChange = () => {
      const active = v.webkitPresentationMode === "picture-in-picture";
      setPipActive(active);
      onPipChange?.(active);
    };
    v.addEventListener("webkitpresentationmodechanged", onWebkitChange);

    return () => {
      v.removeEventListener("enterpictureinpicture", onEnter);
      v.removeEventListener("leavepictureinpicture", onLeave);
      v.removeEventListener("webkitpresentationmodechanged", onWebkitChange);
    };
  }, [onPipChange]);

  const exitPiP = React.useCallback(async () => {
    try {
      if (document.pictureInPictureElement) {
        await document.exitPictureInPicture();
        return;
      }
    } catch {}
    const v = videoRef.current;
    if (v?.webkitPresentationMode === "picture-in-picture" && v.webkitSetPresentationMode) {
      try { v.webkitSetPresentationMode("inline"); } catch {}
    }
  }, []);

  const togglePiP = React.useCallback(async () => {
    const v = videoRef.current;
    if (!v) return;

    // Standard PiP
    if ("pictureInPictureEnabled" in document && document.pictureInPictureEnabled && "requestPictureInPicture" in v) {
      try {
        if (document.pictureInPictureElement) {
          await document.exitPictureInPicture();
        } else {
          if (v.paused) { await v.play().catch(()=>{}); }
          await v.requestPictureInPicture();
        }
        return;
      } catch (e) {
        console.warn("PiP error (standard):", e);
      }
    }

    // Safari fallback
    if (v.webkitSupportsPresentationMode && typeof v.webkitSetPresentationMode === "function") {
      try {
        const next = (v.webkitPresentationMode === "picture-in-picture") ? "inline" : "picture-in-picture";
        if (next === "picture-in-picture" && v.paused) { await v.play().catch(()=>{}); }
        v.webkitSetPresentationMode(next);
      } catch (e) {
        console.warn("PiP error (webkit):", e);
      }
    }
  }, []);

  // Expose imperative API to parent
  React.useImperativeHandle(ref, () => ({
    togglePiP,
    exitPiP,
    isPipSupported: () => pipSupported,
    isPipActive: () => pipActive,
    getVideo: () => videoRef.current,
  }), [togglePiP, exitPiP, pipSupported, pipActive]);

  // ---- Preloader ----
  const ensurePreloader = React.useCallback(() => {
    if (!preloaderRef.current) {
      const p = document.createElement("video");
      p.preload = "auto";
      p.crossOrigin = "anonymous";
      p.style.display = "none";
      document.body.appendChild(p);
      preloaderRef.current = p;
    }
    return preloaderRef.current;
  }, []);

  const beginPreloadNext = React.useCallback(() => {
    if (internalQueue.length < 2 || nextReadyRef.current) return;
    const nextUrl = internalQueue[1];

    const p = ensurePreloader();
    nextReadyRef.current = false;

    const onReady = () => { nextReadyRef.current = true; p.removeEventListener("canplaythrough", onReady); };
    p.addEventListener("canplaythrough", onReady, { once: true });

    p.src = nextUrl;
    p.load?.();
  }, [internalQueue, ensurePreloader]);

  // ---- Handlers on main <video> ----
  const onTimeUpdate = React.useCallback((e) => {
    const v = e.currentTarget;
    if (!v?.duration) return;

    const ct = v.currentTime || 0;
    if (ct > maxSeenRef.current) maxSeenRef.current = ct;

    const remain = v.duration - ct;
    if (Number.isFinite(remain) && (remain <= preloadThreshold || v.duration < preloadThreshold * 1.6)) {
      beginPreloadNext();
    }
  }, [beginPreloadNext, preloadThreshold]);

  const onSeeking = React.useCallback((e) => {
    const v = e.currentTarget;
    const ct = v.currentTime || 0;
    if (ct > maxSeenRef.current + 0.25) {
      v.currentTime = maxSeenRef.current;
    }
  }, []);

  const onRateChange = React.useCallback((e) => {
    const v = e.currentTarget;
    if (v.playbackRate !== 1) v.playbackRate = 1;
  }, []);

  const onEnded = React.useCallback(async () => {
    setIsPlaying(false);
    setInternalQueue((q) => q.slice(1));
  }, []);

  // cleanup preloader on unmount
  React.useEffect(() => {
    return () => {
      const p = preloaderRef.current;
      if (p?.parentNode) p.parentNode.removeChild(p);
      preloaderRef.current = null;
    };
  }, []);

  return (
    <div style={{ width: "100%" }}>
      <video
        ref={videoRef}
        controls
        playsInline
        onTimeUpdate={onTimeUpdate}
        onSeeking={onSeeking}
        onRateChange={onRateChange}
        onEnded={onEnded}
        style={{ width: "100%", borderRadius: 12, background: "black" }}
      />
      {showPipButton && (
        <div style={{ marginTop: 8, display: "flex", justifyContent: "flex-end" }}>
          <button
            onClick={togglePiP}
            disabled={!pipSupported}
            style={{
              padding: "6px 10px",
              borderRadius: 10,
              border: "1px solid rgba(148,163,184,0.4)",
              background: "transparent",
              color: "inherit",
              fontWeight: 600,
              cursor: pipSupported ? "pointer" : "not-allowed",
              opacity: pipSupported ? 1 : 0.5
            }}
            title={pipSupported ? (pipActive ? "Exit Pop-out" : "Pop-out") : "PiP not supported"}
          >
            {pipActive ? "Exit Pop-out" : "Pop-out"}
          </button>
        </div>
      )}
    </div>
  );
});

export default PlaylistPlayer;
