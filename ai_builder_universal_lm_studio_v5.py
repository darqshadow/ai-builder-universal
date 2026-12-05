bl_info = {
    "name": "AI Builder - LM Studio",
    "author": "OpenAI",
    "version": (5, 0, 0),
    "blender": (4, 2, 0),
    "location": "View3D > Sidebar > AI Builder",
    "description": "Procedural scene builder connected to LM Studio",
    "category": "3D View",
}

import bpy
import json
import urllib.request
import urllib.error
import math
import re
from mathutils import Vector

DEFAULT_ENDPOINT = "http://localhost:1235/v1"
DEFAULT_MODEL = "qwen2.5-coder-7b-instruct"


# -------------------- Helpers --------------------

def make_material(name, color, roughness=0.65, metallic=0.0):
    mat = bpy.data.materials.get(name)
    if mat is None:
        mat = bpy.data.materials.new(name=name)
    mat.diffuse_color = (*color, 1.0)
    mat.use_nodes = True
    bsdf = mat.node_tree.nodes.get("Principled BSDF")
    if bsdf:
        bsdf.inputs["Base Color"].default_value = (*color, 1.0)
        bsdf.inputs["Roughness"].default_value = roughness
        bsdf.inputs["Metallic"].default_value = metallic
    return mat


def assign_mat(obj, mat):
    if obj and mat:
        if obj.data and hasattr(obj.data, "materials"):
            obj.data.materials.clear()
            obj.data.materials.append(mat)
    return obj


def cube(name, location, scale, material=None, bevel=0.0):
    bpy.ops.mesh.primitive_cube_add(size=1, location=location)
    obj = bpy.context.object
    obj.name = name
    obj.dimensions = scale
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    if bevel:
        mod = obj.modifiers.new("Soft edges", "BEVEL")
        mod.width = bevel
        mod.segments = 3
        obj.modifiers.new("Weighted corner normals", "WEIGHTED_NORMAL")
    return assign_mat(obj, material)


def uv_sphere(name, location, scale, material=None):
    bpy.ops.mesh.primitive_uv_sphere_add(segments=24, ring_count=16, location=location)
    obj = bpy.context.object
    obj.name = name
    obj.scale = scale
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    bpy.ops.object.shade_smooth()
    return assign_mat(obj, material)


def cylinder(name, location, radius, depth, material=None, vertices=24, rotation=None):
    bpy.ops.mesh.primitive_cylinder_add(vertices=vertices, radius=radius, depth=depth,
                                        location=location, rotation=rotation or (0, 0, 0))
    obj = bpy.context.object
    obj.name = name
    if material:
        assign_mat(obj, material)
    bevel = obj.modifiers.new("Edge highlights", "BEVEL")
    bevel.width = min(radius * 0.12, 0.04)
    bevel.segments = 2
    obj.modifiers.new("Weighted normals", "WEIGHTED_NORMAL")
    return obj


def cone(name, location, radius1, radius2, depth, material=None, vertices=24):
    bpy.ops.mesh.primitive_cone_add(vertices=vertices, radius1=radius1, radius2=radius2,
                                    depth=depth, location=location)
    obj = bpy.context.object
    obj.name = name
    return assign_mat(obj, material)


def beam_between(name, a, b, radius, material):
    a, b = Vector(a), Vector(b)
    direction = b - a
    obj = cylinder(name, (a + b) / 2, radius, direction.length, material, 16)
    obj.rotation_mode = "QUATERNION"
    obj.rotation_quaternion = direction.to_track_quat("Z", "Y")
    return obj


def clear_scene():
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)
    for datablocks in (bpy.data.meshes, bpy.data.curves, bpy.data.materials):
        # Keep material datablocks if other Blender data may still use them;
        # generated objects are removed, so unused ones can be safely reused.
        pass


# -------------------- Style and scene setup --------------------

def detect_style(prompt):
    p = prompt.lower()
    photo_words = ("fotorealist", "jak prawdziwe zdjęcie", "realistyczne zdjęcie",
                   "photoreal", "photo realistic", "real photo")
    game_words = ("styl gry", "z gry", "game style", "gra 3d", "realistyczna postać z gry")
    cartoon_words = ("kresków", "cartoon", "stylizowan", "bajkow")
    if any(w in p for w in photo_words):
        return "PHOTO"
    if any(w in p for w in game_words):
        return "GAME"
    if any(w in p for w in cartoon_words):
        return "CARTOON"
    return "GAME"


def setup_render_style(style):
    scene = bpy.context.scene
    # EEVEE is selected for reasonable performance on modest hardware.
    try:
        scene.render.engine = "BLENDER_EEVEE_NEXT"
    except Exception:
        pass

    scene.render.resolution_x = 1280 if style == "PHOTO" else 1100
    scene.render.resolution_y = 720 if style == "PHOTO" else 700
    scene.render.resolution_percentage = 100 if style == "PHOTO" else 80

    if style == "PHOTO":
        scene.render.image_settings.file_format = "PNG"
        scene.render.film_transparent = False
        scene.view_settings.view_transform = "AgX"
        scene.view_settings.look = "AgX - Medium High Contrast"
        scene.render.resolution_percentage = 100
        world_color = (0.18, 0.20, 0.24, 1)
        energy, size = 1500, 7.0
    elif style == "CARTOON":
        scene.view_settings.view_transform = "Standard"
        scene.view_settings.look = "Medium High Contrast"
        world_color = (0.10, 0.10, 0.10, 1)
        energy, size = 1100, 6.0
    else:
        scene.view_settings.view_transform = "AgX"
        scene.view_settings.look = "AgX - Medium High Contrast"
        world_color = (0.12, 0.14, 0.18, 1)
        energy, size = 1250, 6.0

    world = scene.world or bpy.data.worlds.new("AI Builder World")
    scene.world = world
    world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    if bg:
        bg.inputs["Color"].default_value = world_color
        bg.inputs["Strength"].default_value = 0.35 if style == "PHOTO" else 0.25

    # Remove old generated camera/lights only; other scene objects remain.
    for obj in list(bpy.data.objects):
        if obj.name.startswith("AI Studio ") and obj.type in {"LIGHT", "CAMERA"}:
            bpy.data.objects.remove(obj, do_unlink=True)

    bpy.ops.object.light_add(type="AREA", location=(4, -5, 7))
    key = bpy.context.object
    key.name = "AI Studio Key Light"
    key.data.energy = energy
    key.data.shape = "DISK"
    key.data.size = size
    key.rotation_euler = (math.radians(25), 0, math.radians(35))

    bpy.ops.object.light_add(type="AREA", location=(-4, -1, 4))
    fill = bpy.context.object
    fill.name = "AI Studio Fill Light"
    fill.data.energy = energy * 0.35
    fill.data.size = 5
    fill.rotation_euler = (math.radians(20), 0, math.radians(-55))

    bpy.ops.object.camera_add(location=(8, -11, 7))
    cam = bpy.context.object
    cam.name = "AI Studio Camera"
    target = Vector((0, 0, 1.4))
    direction = target - cam.location
    cam.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
    cam.data.lens = 52 if style == "PHOTO" else 48
    scene.camera = cam


# -------------------- Procedural assets --------------------

def build_house():
    wall = make_material("House | warm ivory", (0.78, 0.72, 0.60), 0.82)
    roof = make_material("House | terracotta roof", (0.42, 0.055, 0.035), 0.72)
    glass = make_material("House | blue glass", (0.035, 0.28, 0.48), 0.18, 0.15)
    wood = make_material("House | walnut door", (0.19, 0.075, 0.035), 0.5)
    dark = make_material("House | dark trim", (0.12, 0.10, 0.08), 0.7)
    ground = make_material("House | grass", (0.12, 0.25, 0.10), 0.95)

    cube("House | walls", (0, 0, 1.35), (4.8, 3.8, 2.7), wall, 0.06)
    # Gable roof: two sloping roof panels, meeting along the ridge.
    roof_angle = math.atan2(1.45, 1.95)
    panel_len = math.sqrt(1.95**2 + 1.45**2)
    for side in (-1, 1):
        panel = cube("House | roof slope", (side * 0.98, 0, 3.42),
                     (panel_len + 0.18, 4.15, 0.18), roof, 0.035)
        panel.rotation_euler[1] = -side * roof_angle
    cube("House | chimney", (1.45, 0.65, 4.05), (0.42, 0.48, 1.25), dark, 0.025)

    # Front is -Y
    cube("House | front door", (0, -1.94, 1.0), (0.85, 0.10, 1.95), wood, 0.025)
    uv_sphere("House | door handle", (0.29, -2.02, 1.0), (0.055, 0.035, 0.055),
              make_material("House | brass", (0.65, 0.42, 0.12), 0.25, 0.65))
    for x in (-1.55, 1.55):
        for z in (1.15,):
            cube("House | window frame", (x, -1.97, z), (0.92, 0.12, 0.92), dark, 0.025)
            cube("House | blue window", (x, -2.045, z), (0.78, 0.035, 0.78), glass, 0.01)
            cube("House | window crossbar", (x, -2.07, z), (0.045, 0.025, 0.8), wall)
            cube("House | window crossbar", (x, -2.07, z), (0.8, 0.025, 0.045), wall)
    cube("House | lawn", (0, 0, -0.12), (12, 10, 0.2), ground)


def build_cartoon_person_with_lollipop():
    skin = make_material("Character | skin", (0.78, 0.48, 0.31), 0.55)
    shirt = make_material("Character | shirt", (0.05, 0.24, 0.68), 0.62)
    trousers = make_material("Character | trousers", (0.10, 0.12, 0.18), 0.75)
    shoes = make_material("Character | shoes", (0.035, 0.025, 0.02), 0.45)
    hair = make_material("Character | hair", (0.12, 0.045, 0.018), 0.8)
    white = make_material("Character | eyes", (0.95, 0.95, 0.9), 0.25)
    black = make_material("Character | pupils", (0.015, 0.01, 0.008), 0.2)
    red = make_material("Lollipop | candy", (0.9, 0.025, 0.12), 0.22)
    stick = make_material("Lollipop | stick", (0.9, 0.82, 0.66), 0.4)

    # Torso, neck and head
    uv_sphere("Character | torso", (0, 0, 1.55), (0.48, 0.30, 0.62), shirt)
    cylinder("Character | neck", (0, 0, 2.22), 0.16, 0.22, skin)
    uv_sphere("Character | head", (0, 0, 2.72), (0.48, 0.42, 0.52), skin)
    uv_sphere("Character | hair cap", (0, 0.025, 3.03), (0.49, 0.43, 0.28), hair)
    # Eyes face toward -Y
    for x in (-0.17, 0.17):
        uv_sphere("Character | eye", (x, -0.385, 2.78), (0.105, 0.055, 0.13), white)
        uv_sphere("Character | pupil", (x, -0.435, 2.77), (0.045, 0.025, 0.065), black)
    # Smile curve
    curve = bpy.data.curves.new("Character | smile curve", "CURVE")
    curve.dimensions = "3D"
    curve.bevel_depth = 0.018
    curve.bevel_resolution = 3
    spline = curve.splines.new("POLY")
    spline.points.add(6)
    for i, p in enumerate(spline.points):
        x = -0.13 + i * (0.26 / 6)
        z = 2.57 + 0.07 * (1 - (x / 0.13) ** 2)
        p.co = (x, -0.405, z, 1)
    smile = bpy.data.objects.new("Character | smile", curve)
    bpy.context.collection.objects.link(smile)
    assign_mat(smile, black)

    # Legs and shoes
    for x in (-0.22, 0.22):
        beam_between("Character | leg", (x, 0, 1.05), (x, 0, 0.35), 0.13, trousers)
        uv_sphere("Character | shoe", (x, -0.10, 0.18), (0.20, 0.32, 0.13), shoes)

    # Left arm down; right arm raised toward lollipop
    beam_between("Character | left upper arm", (-0.40, 0, 1.88), (-0.72, -0.02, 1.48), 0.13, shirt)
    beam_between("Character | left forearm", (-0.72, -0.02, 1.48), (-0.72, -0.12, 1.18), 0.105, skin)
    uv_sphere("Character | left hand", (-0.72, -0.12, 1.12), (0.13, 0.12, 0.14), skin)

    beam_between("Character | right upper arm", (0.40, 0, 1.90), (0.67, -0.03, 2.15), 0.13, shirt)
    beam_between("Character | right forearm", (0.67, -0.03, 2.15), (0.88, -0.12, 2.42), 0.105, skin)
    uv_sphere("Character | right hand", (0.90, -0.12, 2.45), (0.13, 0.12, 0.14), skin)
    beam_between("Lollipop | stick", (0.91, -0.12, 2.47), (1.02, -0.12, 2.98), 0.045, stick)
    uv_sphere("Lollipop | candy", (1.02, -0.12, 3.13), (0.28, 0.13, 0.28), red)


def build_car():
    body = make_material("Car | paint", (0.65, 0.025, 0.035), 0.28, 0.35)
    glass = make_material("Car | glass", (0.035, 0.12, 0.18), 0.16, 0.2)
    tire = make_material("Car | rubber", (0.018, 0.018, 0.02), 0.9)
    metal = make_material("Car | alloy", (0.45, 0.48, 0.5), 0.25, 0.75)
    cube("Car | lower body", (0, 0, 0.65), (4.0, 1.8, 0.72), body, 0.22)
    cube("Car | cabin", (-0.15, 0, 1.22), (2.05, 1.55, 0.85), body, 0.22)
    cube("Car | windshield", (0.91, -0.01, 1.28), (0.045, 1.34, 0.57), glass, 0.025)
    cube("Car | rear window", (-1.18, 0, 1.28), (0.04, 1.3, 0.55), glass, 0.02)
    for x in (-1.25, 1.25):
        for y in (-0.92, 0.92):
            cylinder("Car | tire", (x, y, 0.43), 0.42, 0.20, tire, 32, (math.pi/2, 0, 0))
            cylinder("Car | hub", (x, y * 1.08, 0.43), 0.20, 0.22, metal, 24, (math.pi/2, 0, 0))


def build_tree():
    trunk = make_material("Tree | bark", (0.20, 0.075, 0.025), 0.95)
    leaves = make_material("Tree | leaves", (0.08, 0.32, 0.08), 0.85)
    cylinder("Tree | trunk", (0, 0, 1.25), 0.22, 2.5, trunk, 16)
    uv_sphere("Tree | crown lower", (0, 0, 2.55), (1.15, 1.05, 1.0), leaves)
    uv_sphere("Tree | crown upper", (0.05, 0, 3.35), (0.82, 0.8, 0.85), leaves)


def build_table_chair():
    wood = make_material("Furniture | wood", (0.32, 0.14, 0.055), 0.5)
    cube("Table | top", (0, 0, 1.35), (2.2, 1.3, 0.16), wood, 0.04)
    for x in (-0.92, 0.92):
        for y in (-0.48, 0.48):
            cube("Table | leg", (x, y, 0.66), (0.13, 0.13, 1.3), wood, 0.025)
    cube("Chair | seat", (0, -1.15, 0.72), (0.9, 0.85, 0.14), wood, 0.035)
    cube("Chair | back", (0, -1.52, 1.25), (0.9, 0.14, 1.05), wood, 0.035)
    for x in (-0.36, 0.36):
        cube("Chair | front leg", (x, -0.88, 0.36), (0.10, 0.10, 0.72), wood)
        cube("Chair | rear leg", (x, -1.45, 0.36), (0.10, 0.10, 0.72), wood)


# -------------------- LM Studio fallback --------------------

def ask_lm_studio(prompt, endpoint, model):
    system = """You convert a short 3D scene request into simple Blender primitive instructions.
Return ONLY valid JSON, no markdown, in this exact shape:
{"objects":[{"type":"cube|sphere|cylinder|cone","name":"short name","location":[0,0,0],"scale":[1,1,1],"color":[0.7,0.2,0.1]}]}
Use 1 to 12 objects. Coordinates and scales must be numbers. Scale means full dimensions for cube,
and approximate dimensions for other primitives. Keep objects grouped coherently near origin.
Do not include code, explanations, or extra keys."""
    url = endpoint.rstrip("/") + "/chat/completions"
    payload = {
        "model": model,
        "temperature": 0.2,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": prompt},
        ],
    }
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as response:
        result = json.loads(response.read().decode("utf-8"))
    content = result["choices"][0]["message"]["content"]
    # tolerate fenced JSON if the model adds it despite instructions
    content = re.sub(r"^```(?:json)?\\s*|\\s*```$", "", content.strip(), flags=re.I)
    start, end = content.find("{"), content.rfind("}")
    if start < 0 or end < start:
        raise ValueError("Model did not return JSON.")
    return json.loads(content[start:end + 1])


def build_from_ai(prompt, endpoint, model):
    data = ask_lm_studio(prompt, endpoint, model)
    palette = []
    for item in data.get("objects", [])[:12]:
        color = item.get("color", [0.55, 0.55, 0.58])
        if not isinstance(color, list) or len(color) != 3:
            color = [0.55, 0.55, 0.58]
        color = [max(0.0, min(1.0, float(v))) for v in color]
        mat = make_material("AI Object Material", color)
        loc = item.get("location", [0, 0, 0])
        scale = item.get("scale", [1, 1, 1])
        if len(loc) != 3 or len(scale) != 3:
            continue
        loc = tuple(float(v) for v in loc)
        scale = tuple(max(0.05, float(v)) for v in scale)
        kind = str(item.get("type", "cube")).lower()
        name = str(item.get("name", "AI Object"))[:60]
        if kind == "sphere":
            obj = uv_sphere(name, loc, tuple(v / 2 for v in scale), mat)
        elif kind == "cylinder":
            obj = cylinder(name, loc, max(scale[0], scale[1]) / 2, scale[2], mat)
        elif kind == "cone":
            obj = cone(name, loc, max(scale[0], scale[1]) / 2, 0.05, scale[2], mat)
        else:
            obj = cube(name, loc, scale, mat, 0.025)


# -------------------- Blender UI --------------------

class AIBUILDER_Props(bpy.types.PropertyGroup):
    endpoint: bpy.props.StringProperty(name="API Base URL", default=DEFAULT_ENDPOINT)
    model: bpy.props.StringProperty(name="Model", default=DEFAULT_MODEL)
    prompt: bpy.props.StringProperty(name="Opis sceny", default="Stwórz nowoczesny dom", description="Opisz obiekt lub scenę po polsku")
    clear_scene: bpy.props.BoolProperty(name="Wyczyść scenę przed generowaniem", default=True)
    style_info: bpy.props.StringProperty(name="Ostatnio wykryty styl", default="Automatyczny")


class AIBUILDER_OT_test(bpy.types.Operator):
    bl_idname = "aibuilder.test_connection"
    bl_label = "Test połączenia"
    bl_description = "Sprawdź połączenie z lokalnym serwerem LM Studio"

    def execute(self, context):
        props = context.scene.ai_builder_props
        try:
            url = props.endpoint.rstrip("/") + "/models"
            req = urllib.request.Request(url, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=10) as response:
                data = json.loads(response.read().decode("utf-8"))
            self.report({"INFO"}, "Połączenie poprawne. Serwer LM Studio odpowiada.")
        except Exception as exc:
            self.report({"ERROR"}, "Błąd połączenia: " + str(exc)[:180])
        return {"FINISHED"}


class AIBUILDER_OT_generate(bpy.types.Operator):
    bl_idname = "aibuilder.generate_scene"
    bl_label = "Generuj scenę"
    bl_description = "Wygeneruj scenę na podstawie polskiego opisu"

    def execute(self, context):
        props = context.scene.ai_builder_props
        prompt = props.prompt.strip()
        if not prompt:
            self.report({"WARNING"}, "Wpisz opis sceny.")
            return {"CANCELLED"}

        if props.clear_scene:
            clear_scene()

        style = detect_style(prompt)
        props.style_info = {"PHOTO": "Fotorealistyczny", "GAME": "Styl gry 3D",
                            "CARTOON": "Kreskówkowy"}[style]
        setup_render_style(style)

        p = prompt.lower()
        try:
            if any(w in p for w in ("dom", "domek", "willa", "chat", "house")):
                build_house()
            elif any(w in p for w in ("osoba", "człowiek", "czlowiek", "postać", "postac", "lizak")):
                build_cartoon_person_with_lollipop()
                if style == "PHOTO":
                    self.report({"WARNING"}, "Utworzono proceduralną postać bazową; to nie jest skan ani profesjonalna siatka człowieka.")
            elif any(w in p for w in ("samochód", "samochod", "auto", "car")):
                build_car()
            elif any(w in p for w in ("drzewo", "tree")):
                build_tree()
            elif any(w in p for w in ("stół", "stol", "krzesło", "krzeslo", "mebel", "table", "chair")):
                build_table_chair()
            else:
                build_from_ai(prompt, props.endpoint, props.model)

            # Select generated objects and frame the scene in the viewport.
            bpy.ops.object.select_all(action="DESELECT")
            for obj in bpy.context.scene.objects:
                if obj.type in {"MESH", "CURVE"} and not obj.name.startswith("AI Studio"):
                    obj.select_set(True)
            active = bpy.context.view_layer.objects.active
            if active is None:
                selected = [o for o in bpy.context.selected_objects]
                if selected:
                    bpy.context.view_layer.objects.active = selected[0]
            self.report({"INFO"}, "Scena utworzona. Styl: " + props.style_info)
        except urllib.error.URLError as exc:
            self.report({"ERROR"}, "Nie można połączyć z LM Studio. Uruchom serwer na porcie 1235. " + str(exc)[:100])
            return {"CANCELLED"}
        except Exception as exc:
            self.report({"ERROR"}, "Błąd generowania: " + str(exc)[:180])
            return {"CANCELLED"}
        return {"FINISHED"}


class AIBUILDER_PT_panel(bpy.types.Panel):
    bl_label = "AI Builder"
    bl_idname = "AIBUILDER_PT_panel_v5"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "AI Builder"

    def draw(self, context):
        layout = self.layout
        props = context.scene.ai_builder_props

        box = layout.box()
        box.label(text="LM Studio")
        box.prop(props, "endpoint")
        box.prop(props, "model")
        box.operator("aibuilder.test_connection", icon="URL")

        layout.separator()
        layout.label(text="Opis sceny")
        layout.prop(props, "prompt", text="")
        layout.prop(props, "clear_scene")
        layout.operator("aibuilder.generate_scene", icon="OUTLINER_OB_MESH")

        layout.separator()
        box = layout.box()
        box.label(text="Automatyczny styl")
        box.label(text="Wykryty: " + props.style_info)
        box.label(text="Wpisz np. „fotorealistyczny…”")
        box.label(text="lub „postać z gry 3D…”")


classes = (
    AIBUILDER_Props,
    AIBUILDER_OT_test,
    AIBUILDER_OT_generate,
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
