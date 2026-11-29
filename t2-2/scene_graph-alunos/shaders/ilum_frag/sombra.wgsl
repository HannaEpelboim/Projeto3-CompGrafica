struct Matrix {
  vertex: mat4x4<f32>,
  normal: mat4x4<f32>,
}
@group(1) @binding(0) var<storage, read> matrix: array<Matrix>;

struct Global {
  projection: mat4x4<f32>,   // projecao da camera da luz
}
@group(0) @binding(0) var<uniform> global: Global;

struct VertexOutput {
  @builtin(position) clip_position: vec4<f32>,
}

@vertex
fn vs_main (@builtin(instance_index) instance_index: u32, @location(0) coord: vec3<f32>) -> VertexOutput {
  var out: VertexOutput;
  out.clip_position = global.projection * (matrix[instance_index].vertex * vec4<f32>(coord, 1.0));
  return out;
}