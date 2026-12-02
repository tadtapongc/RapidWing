/**
 * Pro Three.js 3D Wing STL Viewer (aligned with RapidFOAM Studio's viewer.js).
 * Includes synchronous corner orientation trihedron gizmo, visibility toggles,
 * Model/Domain framing, 3D flow arrow, ground grid, and click-to-highlight part chips.
 */

const WING_3D_COLORS = {
  mainplane: 0x38bdf8,
  flap1: 0x34d399,
  flap2: 0xf472b6,
  endplate: 0xa78bfa,
  footplate: 0xfbbf24,
};

class Wing3DViewer {
  constructor(containerId) {
    this.container = document.getElementById(containerId);
    this.initialized = false;
    this.scene = null;
    this.camera = null;
    this.renderer = null;
    this.controls = null;

    this.wingGroup = null;
    this.partMeshes = new Map();
    this.rulesHelper = null;
    this.domainHelper = null;
    this.wakeGroup = null;
    this.cofrMarker = null;
    this.symPlaneMesh = null;
    this.groundGrid = null;
    this.flowArrow = null;
    this.originAxes = null;

    // Corner orientation gizmo
    this.gizmoScene = null;
    this.gizmoCamera = null;

    this.showAxes = true;
    this.showRules = true;
    this.showDomain = false;
    this.showWake = false;
    this.showCofR = false;
    this.showGround = true;
    this.showFlow = true;
    this.focusTarget = 'model'; // 'model' | 'domain'

    this.modelBox = null;
    this.domainBox = null;
  }

  init() {
    if (this.initialized || !this.container || typeof THREE === 'undefined') return;
    const w = this.container.clientWidth || 720;
    const h = this.container.clientHeight || 440;

    this.scene = new THREE.Scene();
    const isLight = document.body.classList.contains('light-theme');
    this.scene.background = new THREE.Color(isLight ? 0xf1f5f9 : 0x08090d);
    this.scene.fog = new THREE.FogExp2(isLight ? 0xf1f5f9 : 0x08090d, isLight ? 0.014 : 0.022);

    this.camera = new THREE.PerspectiveCamera(42, w / h, 0.01, 500);
    this.renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
    this.renderer.setSize(w, h);
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    this.renderer.autoClear = false;
    this.container.innerHTML = '';
    this.container.appendChild(this.renderer.domElement);

    this.controls = new THREE.OrbitControls(this.camera, this.renderer.domElement);
    this.controls.enableDamping = true;
    this.controls.dampingFactor = 0.06;

    // Studio aero lighting (mirrors RapidFOAM viewer.js)
    this.scene.add(new THREE.AmbientLight(0xffffff, 0.45));
    this.scene.add(new THREE.HemisphereLight(0xffffff, 0x1e293b, 0.75));
    const dir1 = new THREE.DirectionalLight(0x00d2ff, 0.65);
    dir1.position.set(15, 22, 18);
    this.scene.add(dir1);
    const dir2 = new THREE.DirectionalLight(0xffffff, 0.55);
    dir2.position.set(-15, 12, -18);
    this.scene.add(dir2);

    this.wingGroup = new THREE.Group();
    this.scene.add(this.wingGroup);

    this.wakeGroup = new THREE.Group();
    this.wakeGroup.visible = this.showWake;
    this.scene.add(this.wakeGroup);

    this.cofrMarker = new THREE.Group();
    const cofrSphere = new THREE.Mesh(
      new THREE.SphereGeometry(0.032, 16, 16),
      new THREE.MeshBasicMaterial({ color: 0xf97316 })
    );
    const cofrAxes = new THREE.AxesHelper(0.14);
    this.cofrMarker.add(cofrSphere);
    this.cofrMarker.add(cofrAxes);
    this.cofrMarker.visible = false;
    this.scene.add(this.cofrMarker);

    this.originAxes = new THREE.AxesHelper(0.35);
    this.originAxes.visible = this.showAxes;
    this.scene.add(this.originAxes);

    this.groundGrid = new THREE.GridHelper(
      60,
      60,
      isLight ? 0x0284c7 : 0x00d2ff,
      isLight ? 0xcbd5e1 : 0x1e293b
    );
    this.groundGrid.visible = this.showGround;
    this.scene.add(this.groundGrid);

    this.flowArrow = new THREE.ArrowHelper(
      new THREE.Vector3(0, 0, -1),
      new THREE.Vector3(0.25, 0.85, 0.85),
      0.55,
      0x00e5ff,
      0.14,
      0.08
    );
    this.flowArrow.visible = this.showFlow;
    this.scene.add(this.flowArrow);

    // Synchronous corner trihedron gizmo
    this.gizmoScene = new THREE.Scene();
    this.gizmoCamera = new THREE.PerspectiveCamera(45, 1, 0.1, 10);
    this.gizmoScene.add(new THREE.AxesHelper(1.2));

    const onResize = () => {
      if (!this.container || this.container.style.display === 'none') return;
      const nw = this.container.clientWidth;
      const nh = this.container.clientHeight;
      if (nw > 0 && nh > 0) {
        this.camera.aspect = nw / nh;
        this.camera.updateProjectionMatrix();
        this.renderer.setSize(nw, nh);
      }
    };
    window.addEventListener('resize', onResize);
    if (window.ResizeObserver) {
      new ResizeObserver(onResize).observe(this.container);
    }
    this._onResize = onResize;

    const animate = () => {
      requestAnimationFrame(animate);
      if (this.container.style.display === 'none') return;
      this.controls.update();

      const width = this.container.clientWidth;
      const height = this.container.clientHeight;
      this.renderer.setViewport(0, 0, width, height);
      this.renderer.setScissorTest(false);
      this.renderer.clear();
      this.renderer.render(this.scene, this.camera);

      // Render corner orientation gizmo (84x84 bottom-right)
      if (this.showAxes && width > 120 && height > 120) {
        const gSize = 84;
        this.gizmoCamera.position.copy(this.camera.position).sub(this.controls.target).normalize().multiplyScalar(3.4);
        this.gizmoCamera.up.copy(this.camera.up);
        this.gizmoCamera.lookAt(0, 0, 0);

        this.renderer.clearDepth();
        this.renderer.setScissorTest(true);
        this.renderer.setScissor(width - gSize - 8, 8, gSize, gSize);
        this.renderer.setViewport(width - gSize - 8, 8, gSize, gSize);
        this.renderer.render(this.gizmoScene, this.gizmoCamera);
        this.renderer.setScissorTest(false);
      }
    };
    animate();
    this.initialized = true;
  }

  resize() {
    if (this._onResize) this._onResize();
  }

  setTheme(isLight) {
    if (this.scene) {
      this.scene.background = new THREE.Color(isLight ? 0xf1f5f9 : 0x08090d);
      this.scene.fog = new THREE.FogExp2(isLight ? 0xf1f5f9 : 0x08090d, isLight ? 0.014 : 0.022);
      if (this.groundGrid) {
        const pos = this.groundGrid.position.clone();
        this.scene.remove(this.groundGrid);
        this.groundGrid = new THREE.GridHelper(
          60,
          60,
          isLight ? 0x0284c7 : 0x00d2ff,
          isLight ? 0xcbd5e1 : 0x1e293b
        );
        this.groundGrid.position.copy(pos);
        this.groundGrid.visible = this.showGround;
        this.scene.add(this.groundGrid);
      }
    }
  }

  _createCanvasTextSprite(text, color = '#00f0ff', bgColor = 'rgba(15, 23, 42, 0.88)', scaleFactor = 1.0) {
    const canvas = document.createElement('canvas');
    canvas.width = 320;
    canvas.height = 80;
    const ctx = canvas.getContext('2d');

    ctx.fillStyle = bgColor;
    ctx.beginPath();
    if (ctx.roundRect) ctx.roundRect(4, 4, 312, 72, 12);
    else ctx.rect(4, 4, 312, 72);
    ctx.fill();

    ctx.strokeStyle = color;
    ctx.lineWidth = 4;
    ctx.stroke();

    ctx.font = 'bold 24px -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif';
    ctx.fillStyle = color;
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText(text, 160, 40);

    const texture = new THREE.CanvasTexture(canvas);
    texture.minFilter = THREE.LinearFilter;
    const spriteMat = new THREE.SpriteMaterial({
      map: texture,
      transparent: true,
      depthTest: true,
      depthWrite: false,
    });
    const sprite = new THREE.Sprite(spriteMat);
    sprite.scale.set(2.4 * scaleFactor, 0.60 * scaleFactor, 1.0);
    return sprite;
  }

  _disposeGroup(group) {
    if (!group) return;
    group.traverse((obj) => {
      if (obj.geometry) obj.geometry.dispose();
      if (obj.material) {
        if (Array.isArray(obj.material)) obj.material.forEach(m => m.dispose());
        else {
          if (obj.material.map) obj.material.map.dispose();
          obj.material.dispose();
        }
      }
    });
  }

  setOption(key, visible) {
    if (key === 'axes') {
      this.showAxes = visible;
      if (this.originAxes) this.originAxes.visible = visible;
    } else if (key === 'rules') {
      this.showRules = visible;
      if (this.rulesHelper) this.rulesHelper.visible = visible;
    } else if (key === 'domain') {
      this.showDomain = visible;
      if (this.domainHelper) this.domainHelper.visible = visible;
      if (this.symPlaneMesh) this.symPlaneMesh.visible = visible;
    } else if (key === 'wake') {
      this.showWake = visible;
      if (this.wakeGroup) this.wakeGroup.visible = visible;
    } else if (key === 'cofr') {
      this.showCofR = visible;
      if (this.cofrMarker) this.cofrMarker.visible = visible && !!this.cofrMarker.userData.hasPos;
    } else if (key === 'ground') {
      this.showGround = visible;
      if (this.groundGrid) this.groundGrid.visible = visible;
    } else if (key === 'flow') {
      this.showFlow = visible;
      if (this.flowArrow) this.flowArrow.visible = visible;
    }
  }

  setCfdOverlays({ domainBox, wakeBoxes, cofr, groundMode, symmetryPlane } = {}) {
    this.init();
    if (!this.initialized) return;

    if (domainBox && Array.isArray(domainBox.min) && Array.isArray(domainBox.max)) {
      if (this.domainHelper) {
        this._disposeGroup(this.domainHelper);
        this.scene.remove(this.domainHelper);
        this.domainHelper = null;
      }
      if (this.symPlaneMesh) {
        this.scene.remove(this.symPlaneMesh);
        this.symPlaneMesh = null;
      }

      const minVec = new THREE.Vector3(domainBox.min[0], domainBox.min[1], domainBox.min[2]);
      const maxVec = new THREE.Vector3(domainBox.max[0], domainBox.max[1], domainBox.max[2]);
      this.domainBox = new THREE.Box3(minVec, maxVec);
      const size = new THREE.Vector3().subVectors(maxVec, minVec);
      const center = new THREE.Vector3().addVectors(minVec, maxVec).multiplyScalar(0.5);
      const maxDim = Math.max(size.x, size.y, size.z, 1.0);
      const badgeScale = Math.min(1.45, Math.max(0.65, maxDim / 8.5));

      // RapidFOAM-style Wind Tunnel Domain Assembly
      const domGroup = new THREE.Group();

      // 1. Vibrant Neon Cyan Domain Wireframe Cage
      domGroup.add(new THREE.Box3Helper(this.domainBox, 0x00f0ff));

      // 2. Corner Accent Spheres (8 vertices)
      const spR = Math.max(0.055, Math.min(size.x, size.y, size.z) * 0.022);
      const spGeo = new THREE.SphereGeometry(spR, 10, 10);
      const spMat = new THREE.MeshBasicMaterial({ color: 0x38bdf8 });
      const corners = [
        [minVec.x, minVec.y, minVec.z], [maxVec.x, minVec.y, minVec.z],
        [minVec.x, maxVec.y, minVec.z], [maxVec.x, maxVec.y, minVec.z],
        [minVec.x, minVec.y, maxVec.z], [maxVec.x, minVec.y, maxVec.z],
        [minVec.x, maxVec.y, maxVec.z], [maxVec.x, maxVec.y, maxVec.z],
      ];
      for (const [cx, cy, cz] of corners) {
        const sp = new THREE.Mesh(spGeo, spMat);
        sp.position.set(cx, cy, cz);
        domGroup.add(sp);
      }

      // 3. Translucent Wind Tunnel Enclosure Volume
      const volMesh = new THREE.Mesh(
        new THREE.BoxGeometry(size.x, size.y, size.z),
        new THREE.MeshBasicMaterial({ color: 0x0284c7, transparent: true, opacity: 0.07, side: THREE.DoubleSide, depthWrite: false })
      );
      volMesh.position.copy(center);
      domGroup.add(volMesh);

      // 4. Inlet Face (+Z) & INLET ➔ Sprite Badge (flow along -Z)
      const inletPos = new THREE.Vector3(center.x, center.y, maxVec.z);
      const inletMesh = new THREE.Mesh(
        new THREE.PlaneGeometry(size.x, size.y),
        new THREE.MeshBasicMaterial({ color: 0x0284c7, transparent: true, opacity: 0.24, side: THREE.DoubleSide, depthWrite: false })
      );
      inletMesh.position.copy(inletPos);
      domGroup.add(inletMesh);
      const inletBadge = this._createCanvasTextSprite('INLET  ➔', '#00f0ff', 'rgba(15, 23, 42, 0.9)', badgeScale);
      inletBadge.position.set(inletPos.x, inletPos.y, inletPos.z + 0.18);
      domGroup.add(inletBadge);

      // 5. Outlet Face (-Z) & ➔ OUTLET Sprite Badge
      const outletPos = new THREE.Vector3(center.x, center.y, minVec.z);
      const outletMesh = new THREE.Mesh(
        new THREE.PlaneGeometry(size.x, size.y),
        new THREE.MeshBasicMaterial({ color: 0xea580c, transparent: true, opacity: 0.24, side: THREE.DoubleSide, depthWrite: false })
      );
      outletMesh.position.copy(outletPos);
      domGroup.add(outletMesh);
      const outletBadge = this._createCanvasTextSprite('➔  OUTLET', '#f97316', 'rgba(30, 20, 15, 0.9)', badgeScale);
      outletBadge.position.set(outletPos.x, outletPos.y, outletPos.z - 0.18);
      domGroup.add(outletBadge);

      // 6. Dark Floor Sheet inside Domain
      const floorMesh = new THREE.Mesh(
        new THREE.PlaneGeometry(size.x, size.z),
        new THREE.MeshBasicMaterial({ color: 0x0f172a, transparent: true, opacity: 0.45, side: THREE.DoubleSide, depthWrite: false })
      );
      floorMesh.rotation.x = -Math.PI / 2;
      floorMesh.position.set(center.x, minVec.y, center.z);
      domGroup.add(floorMesh);

      // 7. Symmetry Plane (X = symmetryPlane) + SYMMETRY Sprite Badge
      const symX = typeof symmetryPlane === 'number' ? symmetryPlane : minVec.x;
      const symMesh = new THREE.Mesh(
        new THREE.PlaneGeometry(size.z, size.y),
        new THREE.MeshBasicMaterial({ color: 0x06b6d4, transparent: true, opacity: 0.16, side: THREE.DoubleSide, depthWrite: false })
      );
      symMesh.rotation.y = Math.PI / 2;
      symMesh.position.set(symX, center.y, center.z);
      domGroup.add(symMesh);

      const symBadge = this._createCanvasTextSprite(`SYMMETRY (${symX}m)`, '#38bdf8', 'rgba(15, 23, 42, 0.85)', badgeScale * 0.9);
      symBadge.position.set(symX, maxVec.y - Math.min(0.45, size.y * 0.18), center.z);
      domGroup.add(symBadge);

      domGroup.visible = this.showDomain;
      this.domainHelper = domGroup;
      this.scene.add(this.domainHelper);

      // Align infinite ground grid flush with domain floor
      if (this.groundGrid) {
        this.groundGrid.position.set(center.x, minVec.y, center.z);
      }
      if (this.flowArrow && this.modelBox) {
        const mc = new THREE.Vector3();
        this.modelBox.getCenter(mc);
        this.flowArrow.position.set(mc.x, mc.y, Math.min(maxVec.z - 0.3, this.modelBox.max.z + 0.8));
      }
    }

    if (this.wakeGroup) {
      while (this.wakeGroup.children.length > 0) {
        const ch = this.wakeGroup.children[0];
        this.wakeGroup.remove(ch);
      }
      if (Array.isArray(wakeBoxes)) {
        for (const wb of wakeBoxes) {
          if (!wb || !Array.isArray(wb.min) || !Array.isArray(wb.max)) continue;
          const b3 = new THREE.Box3(
            new THREE.Vector3(wb.min[0], wb.min[1], wb.min[2]),
            new THREE.Vector3(wb.max[0], wb.max[1], wb.max[2])
          );
          const color = String(wb.name || '').toLowerCase().includes('near') ? 0x10b981 : 0xa78bfa;
          this.wakeGroup.add(new THREE.Box3Helper(b3, color));
        }
      }
      this.wakeGroup.visible = this.showWake;
    }

    if (this.cofrMarker) {
      if (Array.isArray(cofr) && cofr.length === 3 && cofr.every(v => typeof v === 'number' && Number.isFinite(v))) {
        this.cofrMarker.position.set(cofr[0], cofr[1], cofr[2]);
        this.cofrMarker.userData.hasPos = true;
        this.cofrMarker.visible = this.showCofR;
      } else {
        this.cofrMarker.userData.hasPos = false;
        this.cofrMarker.visible = false;
      }
    }
  }

  togglePartVisibility(name) {
    const mesh = this.partMeshes.get(name);
    if (!mesh) return true;
    mesh.visible = !mesh.visible;
    return mesh.visible;
  }

  highlightPart(name) {
    const mesh = this.partMeshes.get(name);
    if (!mesh) return;
    const orig = mesh.userData.originalColor;
    mesh.material.color.setHex(0xffffff);
    mesh.material.emissive.setHex(0x38bdf8);
    mesh.material.emissiveIntensity = 0.6;
    setTimeout(() => {
      if (!mesh.material) return;
      mesh.material.color.setHex(orig);
      mesh.material.emissive.setHex(0x000000);
      mesh.material.emissiveIntensity = 0;
    }, 450);
  }

  /** Remove the wing, rules box and domain box, e.g. while another study loads. */
  clearModel() {
    if (!this.initialized) return;
    while (this.wingGroup.children.length > 0) {
      const ch = this.wingGroup.children[0];
      if (ch.geometry) ch.geometry.dispose();
      if (ch.material) ch.material.dispose();
      this.wingGroup.remove(ch);
    }
    this.partMeshes.clear();
    this.modelBox = null;
    if (this.rulesHelper) { this.scene.remove(this.rulesHelper); this.rulesHelper = null; }
    if (this.domainHelper) { this.scene.remove(this.domainHelper); this.domainHelper = null; }
  }

  loadSTLBundle(bundle) {
    this.init();
    if (!this.initialized) return;

    this.clearModel();

    const loader = new THREE.STLLoader();
    const bbox = new THREE.Box3();

    for (const [name, pdata] of Object.entries(bundle.parts || {})) {
      const geom = loader.parse(pdata.stl);
      geom.computeVertexNormals();
      const color = WING_3D_COLORS[name] || 0x60a5fa;
      const mat = new THREE.MeshStandardMaterial({
        color,
        roughness: 0.35,
        metalness: 0.32,
        side: THREE.DoubleSide,
      });
      const mesh = new THREE.Mesh(geom, mat);
      mesh.userData = { name, originalColor: color };
      this.wingGroup.add(mesh);
      this.partMeshes.set(name, mesh);
      bbox.expandByObject(mesh);
    }

    this.modelBox = bbox.isEmpty() ? null : bbox;

    if (bundle.rules_box) {
      const rb = bundle.rules_box;
      const b3 = new THREE.Box3(
        new THREE.Vector3(rb.min[0], rb.min[1], rb.min[2]),
        new THREE.Vector3(rb.max[0], rb.max[1], rb.max[2])
      );
      this.rulesHelper = new THREE.Box3Helper(b3, 0xf59e0b);
      this.rulesHelper.visible = this.showRules;
      this.scene.add(this.rulesHelper);
    }

    if (bundle.domain_box) {
      const db = bundle.domain_box;
      this.domainBox = new THREE.Box3(
        new THREE.Vector3(db.min[0], db.min[1], db.min[2]),
        new THREE.Vector3(db.max[0], db.max[1], db.max[2])
      );
      this.domainHelper = new THREE.Box3Helper(this.domainBox, 0x3b82f6);
      this.domainHelper.visible = this.showDomain;
      this.scene.add(this.domainHelper);
    }

    if (this.modelBox) {
      const c = new THREE.Vector3();
      this.modelBox.getCenter(c);
      if (this.groundGrid) {
        const gy = bundle.ground_mode === 'moving' ? 0.0 : this.modelBox.min.y - 0.15;
        this.groundGrid.position.set(c.x, gy, c.z);
      }
      if (this.flowArrow) {
        this.flowArrow.position.set(c.x, c.y, this.modelBox.max.z + 0.55);
      }
    }

    this.fitView(this.focusTarget);
  }

  fitView(target = 'model') {
    this.focusTarget = target;
    const box = (target === 'domain' && this.domainBox) ? this.domainBox : this.modelBox;
    if (!box || !this.initialized) return;
    const c = new THREE.Vector3();
    const s = new THREE.Vector3();
    box.getCenter(c);
    box.getSize(s);
    const d = Math.max(s.x, s.y, s.z, 0.3) * 1.95;
    this.camera.position.set(c.x + d * 0.9, c.y + d * 0.55, c.z + d * 0.9);
    this.controls.target.copy(c);
    this.controls.update();
  }

  setCamera(angle) {
    const box = (this.focusTarget === 'domain' && this.domainBox) ? this.domainBox : this.modelBox;
    if (!box || !this.initialized) return;
    const c = new THREE.Vector3();
    const s = new THREE.Vector3();
    box.getCenter(c);
    box.getSize(s);
    const d = Math.max(s.x, s.y, s.z, 0.3) * 2.0;

    if (angle === 'side') this.camera.position.set(c.x + d * 1.3, c.y, c.z);
    else if (angle === 'top') this.camera.position.set(c.x, c.y + d * 1.4, c.z + 0.01);
    else if (angle === 'front') this.camera.position.set(c.x, c.y + d * 0.15, c.z + d * 1.4);
    else this.camera.position.set(c.x + d * 0.9, c.y + d * 0.55, c.z + d * 0.9);

    this.controls.target.copy(c);
    this.controls.update();
  }
}
