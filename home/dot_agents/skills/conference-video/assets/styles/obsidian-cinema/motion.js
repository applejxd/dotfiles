export const motion = Object.freeze({
  curve: 'cinema-dolly',
  ease: (t) => (1 - Math.cos(Math.PI * t)) / 2,
  hold_s: 0.35,
  transition_s: 3.50,
  pan_px: 56,
  zoom: 1.14,
});
