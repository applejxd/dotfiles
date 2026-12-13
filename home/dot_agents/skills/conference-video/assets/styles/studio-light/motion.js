export const motion = Object.freeze({
  curve: 'dolly-settle',
  ease: (t) => 1 - (1 - t) ** 3,
  hold_s: 0.18,
  transition_s: 3.30,
  pan_px: 70,
  zoom: 1.12,
});
