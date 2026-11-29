from __future__ import annotations

import time
from typing import Any

import graphics_math as gm
import wgpu
from rendercanvas.glfw import RenderCanvas, loop

from camera3d import *
from pointlight import *
from shader import *
from pipeline import *
from phongmaterial import *
from transform import *
from node import *
from scene import *
from renderer import *
from cube import *
from sphere import *
from luxor.luxor import *
from skybox import *
from texcube import *
from sampler import *
from textureset import *
from algorithm import *
from framebuffer import *
from texdepth import *

canvas: RenderCanvas
device: wgpu.GPUDevice
context: Any
renderer: Renderer
camera: Camera3D
scene: Scene
root: Node
motor: LuxorEngine   # anima os Transforms da luminaria

# instante do quadro anterior, para o dt passado a scene.update
last_t = 0.0

# amostras por pixel do passe principal (MSAA); Renderer e todos os
# pipelines desse passe precisam usar o mesmo valor
SAMPLE_COUNT = 4
# pipeline do passe principal para cada contagem (tecla m alterna 1x/4x)
pipelines: dict[int, Pipeline] = {}

# pipeline do sky
sky_pipelines: dict[int, Pipeline] = {}
sky_node: Node

# pipeline do espelho
esp_pipelines: dict[int, Pipeline] = {}
mirror_node: Node

# shadow mapping
SHADOW_DIM = 1024
LIGHT_POS = (-2.5, 4.0, 2.5)
BIASES = ({"depth_bias": 0, "depth_bias_slope_scale": 0.0},
          {"depth_bias": 1, "depth_bias_slope_scale": 2.0},
          {"depth_bias": 1, "depth_bias_slope_scale": 20.0})
BIAS = 1
PCF_RADII = (0, 1, 2, 4)      # 1x1 (um teste), 3x3, 5x5, 9x9
pcf_index = 1
shadows_on = True
sm_pipelines: dict[int, Pipeline] = {}   # um pipeline de sombra para cada bias
algorithm: Algorithm
shader_cena: Shader
shadow_camera: Camera3D
shadow_fb: Framebuffer
lit_root: Node
scene_sm: Scene
bulb_node: Node

# Medicao do tempo de render. O FPS da janela nao serve: no macOS o compositor
# so entrega a textura da tela a 60 Hz (get_current_texture bloqueia), mesmo sem vsync.
render_ms_sum = 0.0
render_frames = 0
render_t_last = time.perf_counter()


def make_trf (tx: float, ty: float, tz: float,
              sx: float = 1.0, sy: float = 1.0, sz: float = 1.0,
              ry: float = 0.0) -> Transform:
  trf = Transform()
  trf.translate(tx, ty, tz)
  if ry != 0.0:
    trf.rotate(ry, 0.0, 1.0, 0.0)
  trf.scale(sx, sy, sz)
  return trf


def update_shadow_matrix () -> None:
  translate = gm.translate(gm.mat4(1.0), gm.vec3(0.5, 0.5, 0.0))
  scale = gm.scale(gm.mat4(1.0), gm.vec3(0.5, -0.5, 1.0))
  mat = translate @ scale @ shadow_camera.get_proj_matrix((1, 1)) @ shadow_camera.get_view_matrix()
  shader_cena.set_value("shadow_matrix", mat)

def update_shadow_camera () -> None:
  p = bulb_node.get_model_matrix() @ gm.vec4(0.0, 0.0, 0.0, 1.0)
  shadow_camera.set_eye(p[0], p[1], p[2])
  update_shadow_matrix()

def apply_pcf () -> None:
  # raio do filtro; -1 avisa o shader que a sombra esta desligada
  shader_cena.set_value("pcf", float(PCF_RADII[pcf_index]) if shadows_on else -1.0)


def shadow_label () -> str:
  if not shadows_on:
    return "sombra off"
  n = 2 * PCF_RADII[pcf_index] + 1
  return f"sombra PCF {n}x{n} bias {BIAS}"


def reset_timing () -> None:
  global render_ms_sum, render_frames, render_t_last
  render_ms_sum, render_frames = 0.0, 0
  render_t_last = time.perf_counter()

def shadow_pass () -> None:
  # passada 1: desenha a cena da luz so com profundidade. O ceu nao entra
  # ficando fora do lit_root e o espelho usa o pipeline de sombra so aqui
  count = renderer.sample_count
  lit_root.set_pipeline(sm_pipelines[BIAS])
  mirror_node.set_pipeline(sm_pipelines[BIAS])
  algorithm.render_pass(shadow_fb, scene_sm, shadow_camera)
  lit_root.set_pipeline(pipelines[count])
  mirror_node.set_pipeline(esp_pipelines[count])

def initialize (device: wgpu.GPUDevice, target_format: str) -> None:
  global camera, scene, root, sky_node, mirror_node, motor
  global algorithm, shader_cena, shadow_camera, shadow_fb, lit_root, scene_sm, bulb_node

  camera = Camera3D(4.5, 4.0, 7.0)
  camera.set_center(0.0, 0.8, 0.0)
  arcball = camera.create_arcball()
  arcball.attach(canvas)

  # luz no espaco local do bulbo: (0,0,0) e o centro dele; o no de
  # referencia e ligado depois que a luminaria existe (set_reference)
  light = PointLight(0.0, 0.0, 0.0, space="local")

  cinza    = PhongMaterial(0.70, 0.70, 0.70)
  amarelo  = PhongMaterial(0.90, 0.65, 0.10)
  vermelho = PhongMaterial(0.90, 0.20, 0.20)
  verde    = PhongMaterial(0.25, 0.75, 0.35)
  for mat in (cinza, amarelo, vermelho, verde):
    mat.set_shininess(64.0)

  cube = Cube(device)
  sphere = Sphere(device)

  shader = Shader(device, "../shaders/ilum_frag/cena.wgsl", light=light, space="world")
  shader_cena = shader
  shader.set_vertex_buffers([
    {"array_stride": 3 * 4, "step_mode": "vertex",
     "attributes": [{"format": "float32x3", "offset": 0, "var_name": "coord"}]},
    {"array_stride": 3 * 4, "step_mode": "vertex",
     "attributes": [{"format": "float32x3", "offset": 0, "var_name": "normal"}]},
  ])
  # pipelines sao imutaveis: um para cada contagem de amostras
  for count in (1, 4):
    pipelines[count] = Pipeline(shader, target_format, primitive={"cull_mode": "back"},
                                multisample={"count": count})
  for mat in (cinza, amarelo, vermelho, verde):
    shader.add_material(mat)

  # luminaria: os meshes tem ~70 unidades de altura; o no pai escala para
  # ~2,4 e apoia no chao. A escala fica fora do trf_all, que o motor anima.
  # Posicao escolhida para pular para frente/tras (+-3,15 em z) sem bater
  # na esfera vermelha e sem sair do chao
  luxor = Luxor(device)
  for mat in luxor.get_materials():
    shader.add_material(mat)
  luminaria = Node(None, make_trf(2.7, 0.0, -0.5, 0.035, 0.035, 0.035),
                   nodes=[luxor.get_node()])
  # a posicao da luz passa a seguir a matriz de modelo do bulbo a cada quadro
  light.set_reference(luxor.get_light_node())
  bulb_node = luxor.get_light_node()


    # skybox: shader proprio, sem luz, e pipeline proprio sem escrita de profundidade
  env = TexCube(device, "environment_texture", "../images/skybox.jpg")
  env_sampler = Sampler(device, "environment_sampler",
                        address_mode_u="clamp-to-edge", address_mode_v="clamp-to-edge")
  env_textures = TextureSet([env, env_sampler])

  shader_sky = Shader(device, "../shaders/ilum_frag/skybox.wgsl", space="world")
  shader_sky.set_vertex_buffers([
    {"array_stride": 3 * 4, "step_mode": "vertex",
     "attributes": [{"format": "float32x3", "offset": 0, "var_name": "coord"}]},
  ])
  for count in (1, 4):
    sky_pipelines[count] = Pipeline(shader_sky, target_format,
                                    primitive={"cull_mode": "none"},
                                    depth_stencil={"depth_write_enabled": False},
                                    multisample={"count": count})
  shader_sky.add_texture_set(env_textures)
  sky_node = Node(sky_pipelines[SAMPLE_COUNT], SkyBoxTransform(), [env_textures], [SkyBox(device)])


  # esfera espelho
  branco = PhongMaterial(1.0, 1.0, 1.0)
  branco.set_shininess(128.0)

  shader_esp = Shader(device, "../shaders/ilum_frag/espelho.wgsl", light=light, space="world")
  shader_esp.set_vertex_buffers([
    {"array_stride": 3 * 4, "step_mode": "vertex",
     "attributes": [{"format": "float32x3", "offset": 0, "var_name": "coord"}]},
    {"array_stride": 3 * 4, "step_mode": "vertex",
     "attributes": [{"format": "float32x3", "offset": 0, "var_name": "normal"}]},
  ])
  for count in (1, 4):
    esp_pipelines[count] = Pipeline(shader_esp, target_format, primitive={"cull_mode": "back"},
                                    multisample={"count": count})
  shader_esp.add_material(branco)
  shader_esp.add_texture_set(env_textures)
  mirror_node = Node(esp_pipelines[SAMPLE_COUNT], make_trf(-0.3, 0.7, -1.8, 0.7, 0.7, 0.7),
                     [branco, env_textures], [sphere])
  chao = Node(None, make_trf(0.0, -0.2, 0.0, 10.0, 0.2, 10.0), [cinza], [cube])
  caixa = Node(None, make_trf(-1.2, 0.0, 0.2, ry=25.0), [amarelo], [cube])
  esfera_vermelha = Node(None, make_trf(1.4, 0.6, -0.4, 0.6, 0.6, 0.6), [vermelho], [sphere])
  esfera_verde = Node(None, make_trf(0.2, 0.3, 1.5, 0.3, 0.3, 0.3), [verde], [sphere])

  # shadow mapping
  smap = TexDepth(device, "shadow_texture", SHADOW_DIM, SHADOW_DIM)
  shadow_sampler = Sampler(device, "shadow_sampler",
                           address_mode_u="clamp-to-edge", address_mode_v="clamp-to-edge",
                           compare="less-equal")
  shadow_set = TextureSet([smap, shadow_sampler])
  shader.add_texture_set(shadow_set)

  shader_sm = Shader(device, "../shaders/ilum_frag/sombra.wgsl", space="world")
  shader_sm.set_vertex_buffers([
    {"array_stride": 3 * 4, "step_mode": "vertex",
     "attributes": [{"format": "float32x3", "offset": 0, "var_name": "coord"}]},
  ])

  for b in range(len(BIASES)):
    sm_pipelines[b] = Pipeline(shader_sm, None, primitive={"cull_mode": "back"},
                               depth_stencil={"format": "depth32float", **BIASES[b]})

  shadow_fb = Framebuffer([], {
    "view": smap.resource, "depth_clear_value": 1.0,
    "depth_load_op": "clear", "depth_store_op": "store",
  })
  algorithm = Algorithm(device)

  # camera da luz
  shadow_camera = Camera3D(*LIGHT_POS)
  shadow_camera.set_center(0.0, 0.5, 0.0)
  shadow_camera.set_up_dir(0.0, 1.0, 0.0)
  shadow_camera.set_angle(75.0)
  shadow_camera.set_z_planes(1.0, 14.0)
  update_shadow_matrix()
  apply_pcf()

  # lit_root: tudo que recebe e projeta sombra. O ceu fica de fora
  lit_root = Node(pipelines[SAMPLE_COUNT], apps=[shadow_set],
                  nodes=[chao, caixa, esfera_vermelha, esfera_verde, mirror_node, luminaria])
  scene_sm = Scene(lit_root)
  root = Node(None, nodes=[sky_node, lit_root])
  scene = Scene(root)
  # a Scene chama motor.update(dt) a cada scene.update(dt)
  motor = luxor.get_engine()
  scene.add_engine(motor)

def draw () -> None:
  global render_ms_sum, render_frames, render_t_last, last_t
  # avanca as animacoes pelo tempo real decorrido (fora da medicao de render)
  t = time.perf_counter()
  scene.update(t - last_t)
  last_t = t

  target_texture = context.get_current_texture()

  # cronometra so o passe: comeca depois da espera pela textura e
  # termina quando a GPU conclui o trabalho submetido
  t0 = time.perf_counter()
  if shadows_on:
    update_shadow_camera()
    shadow_pass()
  renderer.render(target_texture, scene, camera)
  device.queue.on_submitted_work_done_sync()
  render_ms_sum += (time.perf_counter() - t0) * 1000.0
  render_frames += 1

  # media de ~1 s no titulo, com a resolucao em pixels fisicos
  if time.perf_counter() - render_t_last >= 1.0:
    canvas.set_title(f"Projeto 3 - MSAA {renderer.sample_count}x | $fps fps"
                     f" | render {render_ms_sum / render_frames:.2f} ms"
                     f" | {target_texture.width}x{target_texture.height}"
                     f" | {shadow_label()}")
    render_ms_sum, render_frames = 0.0, 0
    render_t_last = time.perf_counter()


def on_key (event: Any) -> None:
  global render_ms_sum, render_frames, render_t_last
  global shadows_on, pcf_index, BIAS

  if event["key"] == "q":
    canvas.close()
  elif event["key"] == "m":
    # troca a contagem no Renderer (recria as texturas) e o pipeline da raiz
    count = 1 if renderer.sample_count == 4 else 4
    renderer.sample_count = count
    lit_root.set_pipeline(pipelines[count])
    sky_node.set_pipeline(sky_pipelines[count])
    mirror_node.set_pipeline(esp_pipelines[count])
    # reinicia a media para nao misturar medidas de 1x e 4x
    render_ms_sum, render_frames = 0.0, 0
    render_t_last = time.perf_counter()
  # luminaria: cada metodo ignora a tecla se outra animacao estiver
  # rodando ou se a pose atual nao permitir (status "up"/"down")
  elif event["key"] == "a":
    motor.stand_down()      # abaixar (up -> down)
  elif event["key"] == "l":
    motor.stand_up()        # levantar (down -> up)
  elif event["key"] == "f":
    motor.jump_forward()    # pular para frente (so em down)
  elif event["key"] == "t":
    motor.jump_backward()   # pular para tras (so em down)
  elif event["key"] == "p":
    motor.pirouette()       # pirueta: salto girando 360 em Y (so em down)
  elif event["key"] == "ArrowLeft":
    motor.turn_head(15.0)   # gira a cupula em Y
  elif event["key"] == "ArrowRight":
    motor.turn_head(-15.0)
  elif event["key"] == "s":
    # liga/desliga a sombra (sem sombra a passada 1 nem roda)
    shadows_on = not shadows_on
    apply_pcf()
    reset_timing()
  elif event["key"] == "c":
    # tamanho do filtro PCF: 1x1 -> 3x3 -> 5x5 -> 9x9
    pcf_index = (pcf_index + 1) % len(PCF_RADII)
    apply_pcf()
    reset_timing()
  elif event["key"] == "b":
    # bias da passada 1: 0 -> 1 -> 2
    BIAS = (BIAS + 1) % len(BIASES)
    reset_timing()


def main () -> None:
  global canvas, device, context, renderer, last_t

  # $fps e $ms sao substituidos pelo rendercanvas a cada quadro (analise de desempenho)
  canvas = RenderCanvas(size=(800, 600), title="Projeto 3 - $fps fps ($ms ms)",
                        update_mode="continuous", max_fps=60)
  adapter = wgpu.gpu.request_adapter_sync()
  device = adapter.request_device_sync()
  context = canvas.get_context("wgpu")
  target_format = context.get_preferred_format(device.adapter)
  context.configure(device=device, format=target_format)

  renderer = Renderer(device, depth_test=True, clear_value=(0.9, 0.9, 0.9, 1.0),
                      sample_count=SAMPLE_COUNT)

  initialize(device, target_format)
  # depois do carregamento dos meshes, para o primeiro dt nao ser enorme
  last_t = time.perf_counter()

  canvas.add_event_handler(on_key, "key_down")
  canvas.request_draw(draw)
  loop.run()


if __name__ == "__main__":
  main()