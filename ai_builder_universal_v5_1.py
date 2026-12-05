bl_info = {
    "name": "AI Builder Universal - LM Studio",
    "author": "AI Builder",
    "version": (5, 1, 0),
    "blender": (4, 2, 0),
    "location": "View3D > Sidebar > AI Builder",
    "description": "Procedural scene builder with LM Studio and GitHub updater",
    "category": "3D View",
}

import bpy
import json
import urllib.request
import urllib.error
import math
import re
import os
import tempfile
from mathutils import Vector

DEFAULT_ENDPOINT = "http://localhost:1235/v1"
DEFAULT_MODEL = "qwen2.5-coder-7b-instruct"
UPDATE_URL = "https://raw.githubusercontent.com/darqshadow/ai-builder-universal/refs/heads/main/ai_builder_universal_v5_1.py"
ADDON_VERSION = (5, 1, 0)


# ---------- Geometry and materials ----------

def mat(name, color, roughness=0.65, metallic=0.0):
    material = bpy.data.materials.get(name) or bpy.data.materials.new(name)
    material.diffuse_color = (*color, 1)
    material.use_nodes = True
    bsdf = material.node_tree.nodes.get("Principled BSDF")
    if bsdf:
        bsdf.inputs["Base Color"].default_value = (*color, 1)
        bsdf.inputs["Roughness"].default_value = roughness
        bsdf.inputs["Metallic"].default_value = metallic
    return material


def apply_mat(obj, material):
    if obj and getattr(obj.data, "materials", None) is not None:
        obj.data.materials.clear()
        obj.data.materials.append(material)
    return obj


def box(name, loc, dims, material=None, bevel=0):
    bpy.ops.mesh.primitive_cube_add(size=1, location=loc)
    obj = bpy.context.object
    obj.name = name
    obj.dimensions = dims
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    if bevel:
        mod = obj.modifiers.new("Rounded edges", "BEVEL")
        mod.width = bevel
        mod.segments = 3
        obj.modifiers.new("Weighted normals", "WEIGHTED_NORMAL")
    return apply_mat(obj, material)


def ball(name, loc, scale, material=None):
    bpy.ops.mesh.primitive_uv_sphere_add(segments=32, ring_count=20, location=loc)
    obj = bpy.context.object
    obj.name = name
    obj.scale = scale
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    bpy.ops.object.shade_smooth()
    return apply_mat(obj, material)


def rod(name, a, b, radius, material, vertices=20):
    a, b = Vector(a), Vector(b)
    direction = b - a
    bpy.ops.mesh.primitive_cylinder_add(
        vertices=vertices, radius=radius, depth=direction.length,
        location=(a + b) / 2
    )
    obj = bpy.context.object
    obj.name = name
    obj.rotation_mode = "QUATERNION"
    obj.rotation_quaternion = direction.to_track_quat("Z", "Y")
    bevel = obj.modifiers.new("Soft edges", "BEVEL")
    bevel.width = min(radius * 0.18, 0.035)
    bevel.segments = 2
    obj.modifiers.new("Weighted normals", "WEIGHTED_NORMAL")
    return apply_mat(obj, material)


def cylinder(name, loc, radius, depth, material, rotation=(0, 0, 0)):
    bpy.ops.mesh.primitive_cylinder_add(
        vertices=32, radius=radius, depth=depth, location=loc, rotation=rotation
    )
    obj = bpy.context.object
    obj.name = name
    bpy.ops.object.shade_smooth()
    return apply_mat(obj, material)


def clear_scene():
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)


def build_house():
    wall = mat("AI House | ivory plaster", (0.78, 0.72, 0.60), 0.82)
    roof = mat("AI House | terracotta", (0.42, 0.055, 0.035), 0.72)
    glass = mat("AI House | blue glass", (0.035, 0.28, 0.48), 0.18, 0.15)
    wood = mat("AI House | walnut", (0.19, 0.075, 0.035), 0.5)
    trim = mat("AI House | trim", (0.12, 0.10, 0.08), 0.7)
    grass = mat("AI House | grass", (0.12, 0.25, 0.10), 0.95)

    box("House | walls", (0, 0, 1.35), (4.8, 3.8, 2.7), wall, 0.04)

    # Roof: each rectangular panel runs from the ridge (x=0,z=4.15)
    # down to one eave (x=+/-2.05,z=2.70). Its long local X axis is
    # rotated about Y. The signs below make both outer edges lower.
    rise, half_width = 1.45, 2.05
    angle = math.atan2(rise, half_width)
    slope_length = math.sqrt(rise * rise + half_width * half_width)
    for side in (-1, 1):
        panel = box(
            "House | roof slope",
            (side * half_width / 2, 0, 2.70 + rise / 2),
            (slope_length + 0.20, 4.15, 0.18),
            roof, 0.025
        )
        # Local X vector points from ridge to eave; positive side slopes down.
        panel.rotation_euler[1] = side * angle

    box("House | chimney", (1.45, 0.65, 4.05), (0.42, 0.48, 1.25), trim, 0.02)
    box("House | front door", (0, -1.94, 1.0), (0.85, 0.10, 1.95), wood, 0.025)
    ball("House | handle", (0.29, -2.02, 1.0), (0.055, 0.035, 0.055),
         mat("AI House | brass", (0.65, 0.42, 0.12), 0.25, 0.65))
    for x in (-1.55, 1.55):
        z = 1.15
        box("House | window frame", (x, -1.97, z), (0.92, 0.12, 0.92), trim, 0.025)
        box("House | blue window", (x, -2.045, z), (0.78, 0.035, 0.78), glass, 0.01)
        box("House | window vertical bar", (x, -2.07, z), (0.045, 0.025, 0.8), wall)
        box("House | window horizontal bar", (x, -2.07, z), (0.8, 0.025, 0.045), wall)
    box("House | lawn", (0, 0, -0.12), (12, 10, 0.2), grass)


def build_person(prompt):
    """Stylized, proportion-focused procedural human. Not a scanned/photogrammetric person."""
    p = prompt.lower()
    skin = mat("AI Person | skin", (0.62, 0.37, 0.25), 0.52)
    shirt = mat("AI Person | clothing", (0.06, 0.16, 0.42), 0.72)
    pants = mat("AI Person | trousers", (0.08, 0.10, 0.15), 0.78)
    shoes = mat("AI Person | shoes", (0.025, 0.022, 0.02), 0.5)
    hair = mat("AI Person | hair", (0.055, 0.025, 0.012), 0.85)
    eye = mat("AI Person | eyes", (0.025, 0.018, 0.012), 0.25)
    white = mat("AI Person | eye whites", (0.92, 0.90, 0.82), 0.3)
    candy = mat("AI Person | candy", (0.85, 0.025, 0.08), 0.22)
    stick = mat("AI Person | stick", (0.88, 0.78, 0.58), 0.45)

    seated = any(w in p for w in ("siedzi", "siedzą", "siedzaca", "siedząca", "siedzący"))
    running = any(w in p for w in ("biega", "biegnie", "biegną", "biegnacy", "biegnący"))
    walking = any(w in p for w in ("idzie", "chodzi", "spaceruje", "idący", "chodzący"))
    holding = any(w in p for w in ("trzyma", "trzymają", "z lizakiem", "z telefonem", "z kubkiem"))

    # Character faces toward -Y. Main body proportions are less toy-like than v5.0.
    pelvis_z = 0.98 if not seated else 1.05
    ball("Person | pelvis", (0, 0, pelvis_z), (0.30, 0.22, 0.25), pants)
    ball("Person | torso", (0, 0, 1.55), (0.36, 0.23, 0.53), shirt)
    cylinder("Person | neck", (0, 0, 2.13), 0.105, 0.20, skin)
    ball("Person | head", (0, -0.015, 2.48), (0.27, 0.25, 0.34), skin)
    ball("Person | hair", (0, 0.015, 2.70), (0.28, 0.26, 0.18), hair)
    ball("Person | nose", (0, -0.255, 2.46), (0.055, 0.075, 0.075), skin)
    for x in (-0.105, 0.105):
        ball("Person | eye white", (x, -0.235, 2.54), (0.055, 0.035, 0.065), white)
        ball("Person | pupil", (x, -0.267, 2.535), (0.025, 0.018, 0.035), eye)
    ball("Person | ear L", (-0.275, -0.005, 2.48), (0.055, 0.07, 0.085), skin)
    ball("Person | ear R", (0.275, -0.005, 2.48), (0.055, 0.07, 0.085), skin)

    if seated:
        # Thighs extend forward; lower legs point down.
        for side in (-1, 1):
            hip = (side * 0.17, 0, 1.02)
            knee = (side * 0.18, -0.48, 0.98)
            ankle = (side * 0.18, -0.48, 0.38)
            rod("Person | thigh", hip, knee, 0.13, pants)
            rod("Person | shin", knee, ankle, 0.095, pants)
            ball("Person | shoe", (side * 0.18, -0.60, 0.18), (0.13, 0.25, 0.09), shoes)
    else:
        for side in (-1, 1):
            hip = (side * 0.16, 0, 0.93)
            if running or walking:
                knee = (side * 0.20, -0.16 if side < 0 else 0.18, 0.55)
                ankle = (side * 0.22, -0.34 if side < 0 else 0.34, 0.12)
            else:
                knee = (side * 0.17, 0, 0.48)
                ankle = (side * 0.17, 0, 0.12)
            rod("Person | thigh", hip, knee, 0.13, pants)
            rod("Person | shin", knee, ankle, 0.095, pants)
            ball("Person | shoe", (ankle[0], ankle[1] - 0.10, 0.10),
                 (0.13, 0.24, 0.09), shoes)

    # Arms: one arm can be raised to hold a small prop.
    left_shoulder, right_shoulder = (-0.34, 0, 1.88), (0.34, 0, 1.88)
    if holding:
        elbow_r, hand_r = (0.52, -0.04, 2.08), (0.64, -0.15, 2.28)
    elif running:
        elbow_r, hand_r = (0.52, -0.02, 1.62), (0.66, -0.12, 1.86)
    else:
        elbow_r, hand_r = (0.48, 0, 1.52), (0.50, -0.06, 1.20)
    elbow_l, hand_l = (-0.50, 0, 1.55), (-0.56, -0.08, 1.28)
    for label, shoulder, elbow, hand in (
        ("L", left_shoulder, elbow_l, hand_l),
        ("R", right_shoulder, elbow_r, hand_r),
    ):
        rod("Person | upper arm " + label, shoulder, elbow, 0.105, shirt)
        ball("Person | elbow " + label, elbow, (0.105, 0.105, 0.105), skin)
        rod("Person | forearm " + label, elbow, hand, 0.075, skin)
        ball("Person | hand " + label, hand, (0.095, 0.075, 0.11), skin)

    if holding:
        prop = "lizak" if "lizak" in p else ("telefon" if "telefon" in p else "kubek")
        if prop == "lizak":
            rod("Prop | lollipop stick", (0.64, -0.15, 2.28), (0.70, -0.15, 2.67), 0.025, stick)
            ball("Prop | lollipop candy", (0.70, -0.15, 2.78), (0.15, 0.07, 0.15), candy)
        elif prop == "telefon":
            box("Prop | phone", (0.68, -0.18, 2.40), (0.13, 0.045, 0.23),
                mat("AI Person | phone", (0.025, 0.03, 0.04), 0.25, 0.4), 0.015)
        else:
            cylinder("Prop | cup", (0.68, -0.18, 2.40), 0.07, 0.16,
                     mat("AI Person | cup", (0.8, 0.8, 0.76), 0.25, 0.1))


def build_car():
    paint = mat("AI Car | paint", (0.65, 0.025, 0.035), 0.28, 0.35)
    glass = mat("AI Car | glass", (0.035, 0.12, 0.18), 0.16, 0.2)
    tire = mat("AI Car | rubber", (0.018, 0.018, 0.02), 0.9)
    metal = mat("AI Car | alloy", (0.45, 0.48, 0.5), 0.25, 0.75)
    box("Car | body", (0, 0, 0.65), (4, 1.8, 0.72), paint, 0.2)
    box("Car | cabin", (-0.15, 0, 1.22), (2.05, 1.55, 0.85), paint, 0.2)
    box("Car | windshield", (0.91, -0.01, 1.28), (0.045, 1.34, 0.57), glass, 0.02)
    box("Car | rear glass", (-1.18, 0, 1.28), (0.04, 1.3, 0.55), glass, 0.02)
    for x in (-1.25, 1.25):
        for y in (-0.92, 0.92):
            cylinder("Car | tire", (x, y, 0.43), 0.42, 0.20, tire, (math.pi/2, 0, 0))
            cylinder("Car | hub", (x, y * 1.08, 0.43), 0.20, 0.22, metal, (math.pi/2, 0, 0))


def build_tree():
    trunk = mat("AI Tree | bark", (0.20, 0.075, 0.025), 0.95)
    leaves = mat("AI Tree | leaves", (0.08, 0.32, 0.08), 0.85)
    cylinder("Tree | trunk", (0, 0, 1.25), 0.22, 2.5, trunk)
    ball("Tree | crown lower", (0, 0, 2.55), (1.15, 1.05, 1.0), leaves)
    ball("Tree | crown upper", (0.05, 0, 3.35), (0.82, 0.8, 0.85), leaves)


def build_table_chair():
    wood = mat("AI Furniture | wood", (0.32, 0.14, 0.055), 0.5)
    box("Table | top", (0, 0, 1.35), (2.2, 1.3, 0.16), wood, 0.04)
    for x in (-0.92, 0.92):
        for y in (-0.48, 0.48):
            box("Table | leg", (x, y, 0.66), (0.13, 0.13, 1.3), wood, 0.02)
    box("Chair | seat", (0, -1.15, 0.72), (0.9, 0.85, 0.14), wood, 0.03)
    box("Chair | back", (0, -1.52, 1.25), (0.9, 0.14, 1.05), wood, 0.03)
    for x in (-0.36, 0.36):
        box("Chair | front leg", (x, -0.88, 0.36), (0.10, 0.10, 0.72), wood)
        box("Chair | rear leg", (x, -1.45, 0.36), (0.10, 0.10, 0.72), wood)


# ---------- LM Studio fallback for other objects ----------

def ask_lm_studio(prompt, endpoint, model):
    system = """Convert the request to a compact Blender primitive scene.
Return ONLY JSON: {"objects":[{"type":"cube|sphere|cylinder|cone","name":"name",
"location":[0,0,0],"scale":[1,1,1],"color":[0.7,0.2,0.1]}]}
Use 1-12 coherent objects. Coordinates and dimensions must be numbers."""
    payload = {"model": model, "temperature": 0.2, "messages": [
        {"role": "system", "content": system}, {"role": "user", "content": prompt}]}
    req = urllib.request.Request(
        endpoint.rstrip("/") + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as response:
        result = json.loads(response.read().decode("utf-8"))
    content = result["choices"][0]["message"]["content"].strip()
    content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content, flags=re.I)
    start, end = content.find("{"), content.rfind("}")
    if start < 0 or end < start:
        raise ValueError("Model nie zwrócił poprawnego JSON.")
    return json.loads(content[start:end + 1])


def build_from_ai(prompt, endpoint, model):
    data = ask_lm_studio(prompt, endpoint, model)
    for item in data.get("objects", [])[:12]:
        color = item.get("color", [0.55, 0.55, 0.58])
        if not isinstance(color, list) or len(color) != 3:
            color = [0.55, 0.55, 0.58]
        color = [max(0.0, min(1.0, float(v))) for v in color]
        material = mat("AI Object | material", color)
        loc = item.get("location", [0, 0, 0])
        scale = item.get("scale", [1, 1, 1])
        if len(loc) != 3 or len(scale) != 3:
            continue
        loc = tuple(float(v) for v in loc)
        scale = tuple(max(0.05, float(v)) for v in scale)
        kind = str(item.get("type", "cube")).lower()
        if kind == "sphere":
            ball(str(item.get("name", "AI Sphere"))[:60], loc,
                 tuple(v / 2 for v in scale), material)
        elif kind == "cylinder":
            cylinder(str(item.get("name", "AI Cylinder"))[:60], loc,
                     max(scale[0], scale[1]) / 2, scale[2], material)
        elif kind == "cone":
            bpy.ops.mesh.primitive_cone_add(
                vertices=32, radius1=max(scale[0], scale[1]) / 2,
                radius2=0.04, depth=scale[2], location=loc)
            apply_mat(bpy.context.object, material)
        else:
            box(str(item.get("name", "AI Cube"))[:60], loc, scale, material, 0.02)


# ---------- Style and studio setup ----------

def detect_style(prompt):
    p = prompt.lower()
    if any(w in p for w in ("fotorealist", "jak prawdziwe zdjęcie", "photoreal", "real photo")):
        return "PHOTO"
    if any(w in p for w in ("kresków", "cartoon", "bajkow")):
        return "CARTOON"
    return "GAME"


def setup_render(style):
    scene = bpy.context.scene
    scene.render.engine = "BLENDER_EEVEE_NEXT"
    scene.render.resolution_x = 1280 if style == "PHOTO" else 1100
    scene.render.resolution_y = 720 if style == "PHOTO" else 700
    scene.render.resolution_percentage = 80
    scene.view_settings.view_transform = "AgX" if style != "CARTOON" else "Standard"
    # Set look defensively; Blender versions can expose different look names.
    try:
        scene.view_settings.look = "AgX - Medium High Contrast" if style != "CARTOON" else "Medium High Contrast"
    except Exception:
        pass
    world = scene.world or bpy.data.worlds.new("AI Builder World")
    scene.world = world
    world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    if bg:
        bg.inputs["Color"].default_value = (0.18, 0.20, 0.24, 1)
        bg.inputs["Strength"].default_value = 0.3
    for obj in list(bpy.data.objects):
        if obj.name.startswith("AI Studio ") and obj.type in {"LIGHT", "CAMERA"}:
            bpy.data.objects.remove(obj, do_unlink=True)
    bpy.ops.object.light_add(type="AREA", location=(4, -5, 7))
    light = bpy.context.object
    light.name = "AI Studio Key Light"
    light.data.energy = 1500 if style == "PHOTO" else 1100
    light.data.shape = "DISK"
    light.data.size = 6
    light.rotation_euler = (math.radians(25), 0, math.radians(35))
    bpy.ops.object.light_add(type="AREA", location=(-4, -1, 4))
    fill = bpy.context.object
    fill.name = "AI Studio Fill Light"
    fill.data.energy = 450
    fill.data.size = 5
    bpy.ops.object.camera_add(location=(8, -11, 7))
    camera = bpy.context.object
    camera.name = "AI Studio Camera"
    camera.rotation_euler = (Vector((0, 0, 1.4)) - camera.location).to_track_quat("-Z", "Y").to_euler()
    camera.data.lens = 52
    scene.camera = camera


# ---------- GitHub updater ----------

def remote_version_and_source():
    request = urllib.request.Request(UPDATE_URL, headers={"User-Agent": "AI-Builder-Blender"})
    with urllib.request.urlopen(request, timeout=15) as response:
        source = response.read().decode("utf-8")
    match = re.search(r'"version"\s*:\s*\((\d+)\s*,\s*(\d+)\s*,\s*(\d+)\)', source)
    if not match:
        raise ValueError("Nie znaleziono numeru wersji w pliku na GitHubie.")
    return tuple(int(v) for v in match.groups()), source


class AIBUILDER_Props(bpy.types.PropertyGroup):
    endpoint: bpy.props.StringProperty(name="API Base URL", default=DEFAULT_ENDPOINT)
    model: bpy.props.StringProperty(name="Model", default=DEFAULT_MODEL)
    prompt: bpy.props.StringProperty(name="Opis sceny", default="Stwórz nowoczesny dom")
    clear_scene: bpy.props.BoolProperty(name="Wyczyść scenę przed generowaniem", default=True)
    style_info: bpy.props.StringProperty(name="Wykryty styl", default="Automatyczny")
    update_info: bpy.props.StringProperty(name="Aktualizacje", default="Nie sprawdzono")


class AIBUILDER_OT_test(bpy.types.Operator):
    bl_idname = "aibuilder.test_connection"
    bl_label = "Test połączenia"

    def execute(self, context):
        props = context.scene.ai_builder_props
        try:
            request = urllib.request.Request(props.endpoint.rstrip("/") + "/models")
            with urllib.request.urlopen(request, timeout=10) as response:
                json.loads(response.read().decode("utf-8"))
            self.report({"INFO"}, "Połączenie z LM Studio poprawne.")
        except Exception as exc:
            self.report({"ERROR"}, "Błąd połączenia: " + str(exc)[:160])
        return {"FINISHED"}


class AIBUILDER_OT_generate(bpy.types.Operator):
    bl_idname = "aibuilder.generate_scene"
    bl_label = "Generuj scenę"

    def execute(self, context):
        props = context.scene.ai_builder_props
        prompt = props.prompt.strip()
        if not prompt:
            self.report({"WARNING"}, "Wpisz opis sceny.")
            return {"CANCELLED"}
        try:
            if props.clear_scene:
                clear_scene()
            style = detect_style(prompt)
            props.style_info = {"PHOTO": "Fotorealistyczny (ustawienia renderu)",
                                "GAME": "Realistyczny styl gry 3D",
                                "CARTOON": "Kreskówkowy"}[style]
            setup_render(style)
            p = prompt.lower()
            if any(w in p for w in ("dom", "domek", "willa", "chat", "house")):
                build_house()
            elif any(w in p for w in ("osoba", "człowiek", "czlowiek", "postać", "postac", "lizak", "mężczyzna", "kobieta")):
                build_person(prompt)
                if style == "PHOTO":
                    self.report({"WARNING"}, "Postać proceduralna: nie jest skanem ani profesjonalną siatką fotorealistyczną.")
            elif any(w in p for w in ("samochód", "samochod", "auto", "car")):
                build_car()
            elif any(w in p for w in ("drzewo", "tree")):
                build_tree()
            elif any(w in p for w in ("stół", "stol", "krzesło", "krzeslo", "mebel", "table", "chair")):
                build_table_chair()
            else:
                build_from_ai(prompt, props.endpoint, props.model)
            bpy.ops.object.select_all(action="DESELECT")
            generated = [o for o in bpy.context.scene.objects if o.type in {"MESH", "CURVE"} and not o.name.startswith("AI Studio")]
            for obj in generated:
                obj.select_set(True)
            if generated:
                bpy.context.view_layer.objects.active = generated[0]
                bpy.ops.view3d.view_selected()
            self.report({"INFO"}, "Scena utworzona. Styl: " + props.style_info)
        except urllib.error.URLError as exc:
            self.report({"ERROR"}, "Nie można połączyć z LM Studio: " + str(exc)[:140])
            return {"CANCELLED"}
        except Exception as exc:
            self.report({"ERROR"}, "Błąd generowania: " + str(exc)[:160])
            return {"CANCELLED"}
        return {"FINISHED"}


class AIBUILDER_OT_check_updates(bpy.types.Operator):
    bl_idname = "aibuilder.check_updates"
    bl_label = "Sprawdź aktualizacje"

    def execute(self, context):
        props = context.scene.ai_builder_props
        try:
            version, _source = remote_version_and_source()
            if version > ADDON_VERSION:
                props.update_info = "Dostępna wersja " + ".".join(map(str, version))
                self.report({"INFO"}, "Dostępna aktualizacja. Kliknij Aktualizuj.")
            else:
                props.update_info = "Masz najnowszą wersję (" + ".".join(map(str, ADDON_VERSION)) + ")"
                self.report({"INFO"}, props.update_info)
        except Exception as exc:
            props.update_info = "Nie udało się sprawdzić"
            self.report({"ERROR"}, "Błąd sprawdzania aktualizacji: " + str(exc)[:150])
        return {"FINISHED"}


class AIBUILDER_OT_update(bpy.types.Operator):
    bl_idname = "aibuilder.update_addon"
    bl_label = "Aktualizuj"

    def execute(self, context):
        try:
            version, source = remote_version_and_source()
            if version <= ADDON_VERSION:
                self.report({"INFO"}, "Nie ma nowszej wersji.")
                return {"CANCELLED"}
            current_file = os.path.abspath(__file__)
            if not current_file.lower().endswith(".py"):
                raise RuntimeError("Dodatek musi być zainstalowany jako pojedynczy plik .py.")
            # Validate downloaded source before replacing the installed add-on.
            compile(source, current_file, "exec")
            folder = os.path.dirname(current_file)
            fd, temp_path = tempfile.mkstemp(prefix="ai_builder_update_", suffix=".py", dir=folder)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(source)
                os.replace(temp_path, current_file)
            finally:
                if os.path.exists(temp_path):
                    os.remove(temp_path)
            self.report({"INFO"}, "Aktualizacja pobrana. Uruchom ponownie Blender.")
        except Exception as exc:
            self.report({"ERROR"}, "Aktualizacja nieudana: " + str(exc)[:170])
            return {"CANCELLED"}
        return {"FINISHED"}


class AIBUILDER_PT_panel(bpy.types.Panel):
    bl_label = "AI Builder Universal"
    bl_idname = "AIBUILDER_PT_panel_v51"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "AI Builder"

    def draw(self, context):
        layout = self.layout
        props = context.scene.ai_builder_props
        box_ui = layout.box()
        box_ui.label(text="LM Studio")
        box_ui.prop(props, "endpoint")
        box_ui.prop(props, "model")
        box_ui.operator("aibuilder.test_connection", icon="URL")
        layout.separator()
        layout.label(text="Opis sceny")
        layout.prop(props, "prompt", text="")
        layout.prop(props, "clear_scene")
        layout.operator("aibuilder.generate_scene", icon="OUTLINER_OB_MESH")
        info = layout.box()
        info.label(text="Styl: " + props.style_info)
        info.label(text="Wersja dodatku: 5.1.0")
        update = layout.box()
        update.label(text="Aktualizacje przez GitHub")
        update.operator("aibuilder.check_updates", icon="FILE_REFRESH")
        update.operator("aibuilder.update_addon", icon="IMPORT")
        update.label(text=props.update_info)


classes = (
    AIBUILDER_Props,
    AIBUILDER_OT_test,
    AIBUILDER_OT_generate,
    AIBUILDER_OT_check_updates,
    AIBUILDER_OT_update,
    AIBUILDER_PT_panel,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.ai_builder_props = bpy.props.PointerProperty(type=AIBUILDER_Props)


def unregister():
    if hasattr(bpy.types.Scene, "ai_builder_props"):
        del bpy.types.Scene.ai_builder_props
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)


if __name__ == "__main__":
    register()
