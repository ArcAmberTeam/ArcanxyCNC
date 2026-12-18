declare module 'occt-import-js' {
  export default function initialize(options: { wasmBinary: Uint8Array }): Promise<{
    ReadStepFile(data: Uint8Array, parameters: null): {
      success: boolean
      meshes: Array<{ attributes: { position: { array: number[] } }; index: { array: number[] } }>
    }
  }>
}
