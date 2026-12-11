declare module 'pixi-live2d-display-lipsyncpatch/cubism4' {
  export const Live2DModel: {
    registerTicker: (ticker: unknown) => void;
    from: (
      source: string,
      options?: { autoInteract?: boolean; autoUpdate?: boolean },
    ) => Promise<unknown>;
  };
}
