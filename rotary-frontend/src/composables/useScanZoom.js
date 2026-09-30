import { ref, computed, onMounted, onUnmounted, nextTick } from 'vue'

export const ZOOM_LEVELS = [0.5, 0.75, 1, 1.5, 2, 3, 4]

/**
 * Zoom/Pan-Verhalten für den Scan-Viewer.
 *
 * Aufbau: `scanEl` = umschließender Container (overflow:hidden, zentriert),
 * `stageEl` = Element, das Bild + Overlay-Boxen enthält und transformiert wird.
 * Dadurch sitzen Overlay-Boxen (%, bezogen auf das Bild) immer exakt auf dem Scan.
 *
 * Wird von DocumentDualView (Split-Ansicht) und ScanReader (Vollbild) genutzt.
 */
export function useScanZoom() {
  const scanEl = ref(null)
  const stageEl = ref(null)
  const scale = ref(1)
  const panX = ref(0)
  const panY = ref(0)
  const isPanning = ref(false)
  const panStart = ref({ x: 0, y: 0 })

  const transformStyle = computed(() => {
    // Defensive: NaN/Infinity würde das gesamte transform-Declaring verwerfen
    // und den Viewer still "einfrieren".
    const px = Number.isFinite(panX.value) ? panX.value : 0
    const py = Number.isFinite(panY.value) ? panY.value : 0
    const s = Number.isFinite(scale.value) && scale.value > 0 ? scale.value : 1
    return {
      transform: `translate(${px}px, ${py}px) scale(${s})`,
      cursor: s > 1 ? 'grab' : 'zoom-in',
    }
  })

  function resetView() {
    scale.value = 1
    panX.value = 0
    panY.value = 0
  }

  function zoomIn() {
    const i = ZOOM_LEVELS.findIndex(z => z > scale.value)
    if (i !== -1) scale.value = ZOOM_LEVELS[i]
  }

  function zoomOut() {
    const i = ZOOM_LEVELS.findIndex(z => z >= scale.value)
    if (i > 0) scale.value = ZOOM_LEVELS[i - 1]
  }

  function onWheel(e) {
    e.preventDefault()
    const delta = -Math.sign(e.deltaY)
    if (!Number.isFinite(delta)) return
    const rect = scanEl.value?.getBoundingClientRect()
    if (!rect) return
    const mx = e.clientX - rect.left
    const my = e.clientY - rect.top
    const oldScale = scale.value
    const newScale = Math.min(4, Math.max(0.5, oldScale + delta * 0.25))
    scale.value = newScale
    panX.value = mx - (mx - panX.value) * (newScale / oldScale)
    panY.value = my - (my - panY.value) * (newScale / oldScale)
  }

  function onMouseDown(e) {
    if (scale.value <= 1) return
    isPanning.value = true
    const px = Number.isFinite(panX.value) ? panX.value : 0
    const py = Number.isFinite(panY.value) ? panY.value : 0
    panStart.value = { x: e.clientX - px, y: e.clientY - py }
    if (scanEl.value) scanEl.value.style.cursor = 'grabbing'
  }

  function onMouseMove(e) {
    if (!isPanning.value) return
    panX.value = e.clientX - panStart.value.x
    panY.value = e.clientY - panStart.value.y
  }

  function onMouseUp() {
    isPanning.value = false
    if (scanEl.value) scanEl.value.style.cursor = scale.value > 1 ? 'grab' : 'zoom-in'
  }

  function onClick(e) {
    if (isPanning.value) return
    // Wichtig: Native DOM-Events haben clientX/clientY auf dem Prototype,
    // {...e} liefert daher {} und panX/panY würden NaN -> ungültiges transform.
    onWheel({
      clientX: e.clientX,
      clientY: e.clientY,
      deltaY: -150,
      preventDefault: () => {},
    })
  }

  /**
   * Zentriert eine Region (normalisierte Koordinaten) im Viewport und
   * zoomt ggf. etwas heran - für Highlight-Deep-Links (?bbox=).
   */
  async function focusRegion(bbox, targetScale = 1.5) {
    if (!bbox || !scanEl.value || !stageEl.value) return
    await nextTick()
    const scan = scanEl.value
    const stage = stageEl.value
    const [x1, y1, x2, y2] = bbox
    const s = Math.min(4, Math.max(scale.value, targetScale))
    scale.value = s

    const stageW = stage.offsetWidth
    const stageH = stage.offsetHeight
    const originX = stage.offsetLeft
    const originY = stage.offsetTop
    const centerX = ((x1 + x2) / 2) * stageW
    const centerY = ((y1 + y2) / 2) * stageH

    panX.value = scan.clientWidth / 2 - originX - s * centerX
    panY.value = scan.clientHeight / 2 - originY - s * centerY
  }

  onMounted(() => {
    window.addEventListener('mouseup', onMouseUp)
    window.addEventListener('mousemove', onMouseMove)
  })

  onUnmounted(() => {
    window.removeEventListener('mouseup', onMouseUp)
    window.removeEventListener('mousemove', onMouseMove)
  })

  return {
    scanEl,
    stageEl,
    scale,
    panX,
    panY,
    isPanning,
    transformStyle,
    resetView,
    zoomIn,
    zoomOut,
    onWheel,
    onMouseDown,
    onMouseMove,
    onMouseUp,
    onClick,
    focusRegion,
  }
}
