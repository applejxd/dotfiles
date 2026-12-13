export const motion = Object.freeze({
  curve: 'ink-settle',
  ease: (t) => t * t * (3 - 2 * t),
  hold_s: 0.24,
  transition_s: 2.80,
  pan_px: 64,
  zoom: 1.10,
});
