/**
 * Calls draw once a frame while it says that something still moves, and then sleeps until
 * wake() is called, so that a still 3D view costs no power.
 */
export function frameLoop(draw: () => boolean) {
  let frame = 0;
  const tick = () => {
    frame = 0;
    if (draw()) wake();
  };
  const wake = () => {
    if (!frame) frame = requestAnimationFrame(tick);
  };
  const stop = () => {
    cancelAnimationFrame(frame);
    frame = 0;
  };
  return { wake, stop };
}
