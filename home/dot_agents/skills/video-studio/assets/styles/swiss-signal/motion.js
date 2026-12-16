export const motion = Object.freeze({
  curve: 'print-snap',
  ease: (t) => t < 0.5 ? 2 * t * t : 1 - 2 * (1 - t) ** 2,
  hold_s: 0.30,
  transition_s: 2.25,
  pan_px: 48,
  zoom: 1.04,
});
