# RayLab CAD Reference Patterns & Code Templates

This library provides production-ready parametric patterns and code templates for OpenSCAD, Three.js, and FreeCAD (`App::Part`). Consult this file on-demand when generating mechanical parts, parametric plates, assemblies, or interactive 3D viewers.

---

## 1. Canonical OpenSCAD Parametric CSG & 2D-to-3D Extrusion Patterns

```openscad
// ==========================================
// 1. Top-Level Customizer Header Syntax
// ==========================================
/* [Render Mode] */
render_mode = "assembly"; // ["assembly", "exploded", "single_part", "flat_dxf"]
part_selector = "all";    // ["all", "base_plate", "gusset", "bearing_housing", "rail"]

/* [Kinematics & Explode] */
pos_x = 0;   // [-150:1:150]
pos_y = 0;   // [-100:1:100]
pos_z = 50;  // [0:1:200]
explode = 0; // [0:1:100]

/* [Global Dimensions] */
frame_w = 300;
frame_d = 200;
sheet_t = 6.0;
fastener_m3_dia = 3.2;
$fn = 64; // Precision circle facets

// ==========================================
// 2. True Right-Triangle Gusset (Inward Corner Datum)
// ==========================================
module gusset_triangle(leg_x, leg_y, thickness, relief = 3.0, hole_dia = 3.2) {
  linear_extrude(height = thickness, center = true) {
    difference() {
      polygon(points = [
        [relief, 0],
        [leg_x, 0],
        [0, leg_y],
        [0, relief]
      ]);
      if (hole_dia > 0) {
        translate([leg_x * 0.35, leg_y * 0.35])
          circle(d = hole_dia);
      }
    }
  }
}

// ==========================================
// 3. Parametric Machined/Laser-Cut Plate with Chamfers, Holes & Slots
// ==========================================
module machined_plate(width, height, thickness, chamfer = 0, holes = [], slots = []) {
  linear_extrude(height = thickness, center = true) {
    difference() {
      if (chamfer > 0) {
        polygon(points = [
          [-width/2 + chamfer, -height/2],
          [ width/2 - chamfer, -height/2],
          [ width/2, -height/2 + chamfer],
          [ width/2,  height/2 - chamfer],
          [ width/2 - chamfer,  height/2],
          [-width/2 + chamfer,  height/2],
          [-width/2,  height/2 - chamfer],
          [-width/2, -height/2 + chamfer]
        ]);
      } else {
        square([width, height], center = true);
      }
      for (h = holes) {
        translate([h[0], h[1]])
          circle(d = h[2]);
      }
      for (s = slots) {
        translate([s[0], s[1]])
          square([s[2], s[3]], center = true);
      }
    }
  }
}

// ==========================================
// 4. True Hollow Tube / Bearing / Bushing / Spacer
// ==========================================
module hollow_bearing(od, id, length) {
  difference() {
    cylinder(d = od, h = length, center = true);
    cylinder(d = id, h = length + 0.2, center = true);
  }
}

// ==========================================
// 5. C-Channel Slider Profile / Linear Guide
// ==========================================
module c_channel_profile(width, height, wall_t, length) {
  linear_extrude(height = length, center = true) {
    difference() {
      square([width, height], center = true);
      translate([0, wall_t / 2])
        square([width - 2 * wall_t, height - wall_t + 0.1], center = true);
    }
  }
}
```

---

## 2. Canonical Three.js Constructive Patterns

```javascript
// 1. True Right-Triangle Gusset with Corner Relief Notch (2D Shape -> Extrude)
function createTriangleGusset({ legX, legY, thickness, relief = 3.0, holeDia = 0, material, edgeMaterial }) {
  const shape = new THREE.Shape();
  shape.moveTo(relief, 0);
  shape.lineTo(legX, 0);
  shape.lineTo(0, legY);
  shape.lineTo(0, relief);
  shape.closePath();

  if (holeDia > 0) {
    const hole = new THREE.Path();
    hole.absarc(legX * 0.3, legY * 0.3, holeDia / 2, 0, Math.PI * 2, false);
    shape.holes.push(hole);
  }

  const geom = new THREE.ExtrudeGeometry(shape, { depth: thickness, bevelEnabled: false });
  geom.translate(0, 0, -thickness / 2);
  return buildCadMesh(geom, material, edgeMaterial);
}

// 2. Parametric Plate with Chamfered Corners, Bolt Holes & Slots
function createMachinedPlate({ width, height, thickness, chamfer = 0, holes = [], slots = [], material, edgeMaterial }) {
  const w2 = width / 2, h2 = height / 2, c = chamfer;
  const shape = new THREE.Shape();
  if (c > 0) {
    shape.moveTo(-w2 + c, -h2);
    shape.lineTo(w2 - c, -h2);
    shape.lineTo(w2, -h2 + c);
    shape.lineTo(w2, h2 - c);
    shape.lineTo(w2 - c, h2);
    shape.lineTo(-w2 + c, h2);
    shape.lineTo(-w2, h2 - c);
    shape.lineTo(-w2, -h2 + c);
  } else {
    shape.moveTo(-w2, -h2);
    shape.lineTo(w2, -h2);
    shape.lineTo(w2, h2);
    shape.lineTo(-w2, h2);
  }
  shape.closePath();

  holes.forEach(h => {
    const path = new THREE.Path();
    path.absarc(h.x, h.y, h.dia / 2, 0, Math.PI * 2, true);
    shape.holes.push(path);
  });

  slots.forEach(s => {
    const path = new THREE.Path();
    path.moveTo(s.x - s.w / 2, s.y - s.h / 2);
    path.lineTo(s.x + s.w / 2, s.y - s.h / 2);
    path.lineTo(s.x + s.w / 2, s.y + s.h / 2);
    path.lineTo(s.x - s.w / 2, s.y + s.h / 2);
    path.closePath();
    shape.holes.push(path);
  });

  const geom = new THREE.ExtrudeGeometry(shape, { depth: thickness, bevelEnabled: false, curveSegments: 24 });
  geom.translate(0, 0, -thickness / 2);
  return buildCadMesh(geom, material, edgeMaterial);
}

// 3. True Hollow Tube / Bearing / Bushing / Spacer (Outer Dia + Inner Bore)
function createHollowCylinder({ od, id, length, material, edgeMaterial, segments = 32 }) {
  const shape = new THREE.Shape();
  shape.absarc(0, 0, od / 2, 0, Math.PI * 2, false);
  if (id > 0 && id < od) {
    const bore = new THREE.Path();
    bore.absarc(0, 0, id / 2, 0, Math.PI * 2, true);
    shape.holes.push(bore);
  }
  const geom = new THREE.ExtrudeGeometry(shape, { depth: length, bevelEnabled: false, curveSegments: segments });
  geom.translate(0, 0, -length / 2);
  geom.rotateX(Math.PI / 2);
  return buildCadMesh(geom, material, edgeMaterial);
}
```

---

## 3. Canonical FreeCAD Kinematic Assembly Patterns (`App::Part` & Local Datums)

```python
# ==========================================
# Canonical FreeCAD Kinematic Assembly Pattern (App::Part)
# ==========================================
import FreeCAD as App
import Part

doc = App.newDocument("MachineAssembly")

# 1. Movable Y-Gantry Assembly Container (App::Part with Kinematic Center Origin)
y_gantry = doc.addObject("App::Part", "02_Y_Gantry_Assembly")
y_gantry.Placement.Base = App.Vector(0, 0, 472)  # Dragger handle is centered here

# Child solid in LOCAL coordinates relative to (0, 0, 472)
box_beam = doc.addObject("Part::Feature", "Gantry_Beam")
box_beam.Shape = Part.makeBox(400, 25, 25)
box_beam.Shape.translate(App.Vector(-200, -12.5, -12.5))
y_gantry.addObject(box_beam)

# 2. Nested Child X-Toolhead Assembly Container (App::Part)
x_toolhead = doc.addObject("App::Part", "03_X_Toolhead_Assembly")
x_toolhead.Placement.Base = App.Vector(0, -20.5, 0)  # Local offset relative to Y-Gantry

carriage = doc.addObject("Part::Feature", "Toolhead_Carriage")
carriage.Shape = Part.makeBox(50, 40, 40)
carriage.Shape.translate(App.Vector(-25, -20, -20))
x_toolhead.addObject(carriage)

# Nest Toolhead inside Gantry (Gantry movement carries Toolhead automatically)
y_gantry.addObject(x_toolhead)

doc.recompute()
```
