/**
 * Three.js 3D STL Wing Viewer (matches RapidFOAM Studio palette & framing).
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
    this.domainHelper = null;
    this.center = new THREE.Vector3(0.25, 0.85, -0.15);
    this.radius = 0.6;
  }

  init() {
    if (this.initialized || !this.container || typeof THREE === 'undefined') return;
    const w = this.container.clientWidth || 720;
    const h = this.container.clientHeight || 440;

    this.scene = new THREE.Scene();
    this.scene.background = new THREE.Color(0x090b10);

    this.camera = new THREE.PerspectiveCamera(42, w / h, 0.01, 100);
    this.renderer = new THREE.WebGLRenderer({ antialias: true });
    this.renderer.setSize(w, h);
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    this.container.innerHTML = '';
    this.container.appendChild(this.renderer.domElement);

    this.controls = new THREE.OrbitControls(this.camera, this.renderer.domElement);
    this.controls.enableDamping = true;
    this.controls.dampingFactor = 0.08;

    // Studio three-point lighting
    this.scene.add(new THREE.AmbientLight(0xffffff, 0.55));
    const dir1 = new THREE.DirectionalLight(0xffffff, 0.85);
    dir1.position.set(3, 5, 4);
    this.scene.add(dir1);
    const dir2 = new THREE.DirectionalLight(0x93c5fd, 0.45);
    dir2.position.set(-4, -2, -3);
    this.scene.add(dir2);

    this.scene.add(new THREE.AxesHelper(0.35));
    this.wingGroup = new THREE.Group();
    this.scene.add(this.wingGroup);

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
    this._onResize = onResize;

    const animate = () => {
      requestAnimationFrame(animate);
      if (this.container.style.display !== 'none') {
        this.controls.update();
        this.renderer.render(this.scene, this.camera);
      }
    };
    animate();
    this.initialized = true;
  }

  resize() {
    if (this._onResize) this._onResize();
  }

  loadSTLBundle(bundle) {
    this.init();
    if (!this.initialized) return;

    // Clear previous meshes
    while (this.wingGroup.children.length > 0) {
      const ch = this.wingGroup.children[0];
      if (ch.geometry) ch.geometry.dispose();
      if (ch.material) ch.material.dispose();
      this.wingGroup.remove(ch);
    }
    if (this.domainHelper) {
      this.scene.remove(this.domainHelper);
      this.domainHelper = null;
    }

    const loader = new THREE.STLLoader();
    const bbox = new THREE.Box3();
    let idx = 0;

    for (const [name, pdata] of Object.entries(bundle.parts || {})) {
      const geom = loader.parse(pdata.stl);
      geom.computeVertexNormals();
      const color = WING_3D_COLORS[name] || 0x60a5fa;
      const mat = new THREE.MeshStandardMaterial({
        color,
        roughness: 0.35,
        metalness: 0.18,
        side: THREE.DoubleSide,
      });
      const mesh = new THREE.Mesh(geom, mat);
      this.wingGroup.add(mesh);
      bbox.expandByObject(mesh);
      idx++;
    }

    if (bundle.rules_box) {
      const rb = bundle.rules_box;
      const box3 = new THREE.Box3(
        new THREE.Vector3(rb.min[0], rb.min[1], rb.min[2]),
        new THREE.Vector3(rb.max[0], rb.max[1], rb.max[2])
      );
      this.domainHelper = new THREE.Box3Helper(box3, 0xf59e0b);
      this.scene.add(this.domainHelper);
    }

    if (!bbox.isEmpty()) {
      const sphere = new THREE.Sphere();
      bbox.getBoundingSphere(sphere);
      this.center.copy(sphere.center);
      this.radius = Math.max(sphere.radius, 0.2);
    }
    this.setCamera('iso');
  }

  setCamera(angle) {
    if (!this.initialized) return;
    const d = this.radius * 2.5;
    const c = this.center;
    if (angle === 'side') {
      this.camera.position.set(c.x + d * 1.4, c.y, c.z);
    } else if (angle === 'top') {
      this.camera.position.set(c.x, c.y + d * 1.5, c.z + 0.01);
    } else {
      this.camera.position.set(c.x + d, c.y + d * 0.65, c.z + d * 0.9);
    }
    this.controls.target.copy(c);
    this.controls.update();
  }
}
