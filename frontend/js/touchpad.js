(function () {
  function initTouchpad(socket, notify) {
    const pad = document.getElementById('touchpad');
    if (!pad) return;
    let pointer = null;
    let lastX = 0;
    let lastY = 0;
    let travelled = 0;
    let accumX = 0;
    let accumY = 0;
    let sending = false;

    const flushMove = async () => {
      if (sending || (Math.abs(accumX) < 1 && Math.abs(accumY) < 1)) return;
      const dx = Math.max(-600, Math.min(600, Math.round(accumX)));
      const dy = Math.max(-600, Math.min(600, Math.round(accumY)));
      accumX -= dx;
      accumY -= dy;
      sending = true;
      try { await socket.send('pc.mouse.move_relative', { dx, dy }); }
      catch (error) { notify(error.message, 'error'); }
      finally { sending = false; if (Math.abs(accumX) >= 1 || Math.abs(accumY) >= 1) requestAnimationFrame(flushMove); }
    };

    pad.addEventListener('pointerdown', event => {
      if (event.pointerType === 'mouse' && event.button !== 0) return;
      pointer = event.pointerId;
      lastX = event.clientX;
      lastY = event.clientY;
      travelled = 0;
      pad.setPointerCapture(pointer);
      pad.classList.add('active');
      event.preventDefault();
    });

    pad.addEventListener('pointermove', event => {
      if (pointer !== event.pointerId) return;
      const dx = (event.clientX - lastX) * 2.15;
      const dy = (event.clientY - lastY) * 2.15;
      lastX = event.clientX;
      lastY = event.clientY;
      travelled += Math.abs(dx) + Math.abs(dy);
      accumX += dx;
      accumY += dy;
      if (travelled > 2) requestAnimationFrame(flushMove);
      event.preventDefault();
    });

    const finish = async event => {
      if (pointer !== event.pointerId) return;
      pointer = null;
      pad.classList.remove('active');
      if (travelled < 5) {
        try { await socket.send('pc.mouse.click', { button: 'left', clicks: 1 }); }
        catch (error) { notify(error.message, 'error'); }
      }
    };
    pad.addEventListener('pointerup', finish);
    pad.addEventListener('pointercancel', finish);
    pad.addEventListener('wheel', event => {
      event.preventDefault();
      const amount = Math.max(-20, Math.min(20, Math.round(-event.deltaY / 80)));
      if (!amount) return;
      socket.send('pc.mouse.scroll', { amount }).catch(error => notify(error.message, 'error'));
    }, { passive: false });
  }

  window.initTouchpad = initTouchpad;
})();
