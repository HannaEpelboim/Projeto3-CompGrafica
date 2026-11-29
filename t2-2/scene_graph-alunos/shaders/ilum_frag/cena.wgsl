struct Matrix {
  vertex: mat4x4<f32>,
  normal: mat4x4<f32>,
}
@group(1) @binding(0) var<storage, read> matrix: array<Matrix>;

struct Global {
  projection: mat4x4<f32>, // mundo NDC
  light_ambient: vec3<f32>,
  light_diffuse: vec3<f32>,
  light_specular: vec3<f32>,
  light_position: vec4<f32>,
  camera_position: vec4<f32>,
  shadow_matrix: mat4x4<f32>,   // M = B * Pl * Vl (mundo -> mapa de sombra)
  pcf: f32,                     // raio r do filtro PCF (-1 = sombra desligada)
}

@group(0) @binding(0) var<uniform> global: Global;

struct Material {
  base_color: vec3<f32>,
  opacity: f32,

  specular_color: vec3<f32>,
  shininess: f32,
}
@group(2) @binding(0) var<uniform> material: Material;

@group(3) @binding(0) var shadow_texture: texture_depth_2d;
@group(3) @binding(1) var shadow_sampler: sampler_comparison;

struct VertexOutput {
  @builtin(position) clip_position: vec4<f32>,
  @location(0) normal: vec3<f32>,
  @location(1) world: vec3<f32>,
  @location(2) texcoord_sm: vec4<f32>,
}

// Phong por fragmento, no espaco do mundo, luz pontual.
@vertex
fn vs_main (@builtin(instance_index) instance_index: u32, @location(0) coord: vec3<f32>, @location(1) normal: vec3<f32>) -> VertexOutput {
  let m = matrix[instance_index];
  var out: VertexOutput;
  let p = m.vertex * vec4<f32>(coord, 1.0);          // o vertice no mundo
  out.world = p.xyz;
  out.normal = (m.normal * vec4<f32>(normal, 0.0)).xyz;
  out.texcoord_sm = global.shadow_matrix * p;        
  out.clip_position = global.projection * p;         // na tela da camera
  return out;
}

fn shadow_test (st: vec2<f32>, z: f32) -> f32 {
  return textureSampleCompareLevel(shadow_texture, shadow_sampler, st, z);
}

// PCF: media de (2r+1)^2 testes em volta de (s, t); r = 0 e um teste so
fn pcf (st: vec2<f32>, z: f32) -> f32 {
  let size = vec2<f32>(textureDimensions(shadow_texture));
  let r = i32(global.pcf);
  var sum = 0.0;
  for (var j = -r; j <= r; j++) {
    for (var i = -r; i <= r; i++) {
      let offset = vec2<f32>(f32(i), f32(j)) / size;   
      sum += shadow_test(st + offset, z);
    }
  }
  return sum / f32((2 * r + 1) * (2 * r + 1));
}

fn visibility (texcoord_sm: vec4<f32>) -> f32 {
  if (global.pcf < 0.0) {
    return 1.0;                                      // sombra desligada
  }
  let q = texcoord_sm.xyz / texcoord_sm.w;           
  let st = q.xy;                                     // onde ler no mapa
  let z = q.z;                                       // profundidade da luz
  let outside = st.x < 0.0 || st.x > 1.0 || st.y < 0.0 || st.y > 1.0;
  if (outside || z > 1.0) {
    return 1.0;                                      // fora do mapa iluminado
  }
  return pcf(st, z);
}

@fragment
fn fs_main (in: VertexOutput) -> @location(0) vec4<f32> {
  let normal = normalize(in.normal);
  let light = normalize(global.light_position.xyz - in.world);
  let view = normalize(global.camera_position.xyz - in.world);
  let vis = visibility(in.texcoord_sm);

  var color = material.base_color * global.light_ambient;  
  let ndotl = dot(normal, light);
  if (ndotl > 0.0) {
    let refl = normalize(reflect(-light, normal));
    let diffuse = material.base_color * global.light_diffuse * ndotl;
    let specular = material.specular_color * global.light_specular
                   * pow(max(0.0, dot(refl, view)), material.shininess);
    color += vis * (diffuse + specular);
  }
  return vec4<f32>(color, 1.0);
}