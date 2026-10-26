// Buttons and everything that sits on a panel: blended like Sprites/Default (no depth write, so the
// panel behind still shows its own edge glow through translucent buttons), with the Jarvis HUD edge
// (JarvisPanelEdge.cginc). Replaced Sprites/Default on PanelMaterial 2026-10-26.
Shader "Jarvis/PanelFront"
{
    Properties
    {
        _Color ("Color", Color) = (1,1,1,1)
        _Edge ("Edge", Color) = (0.4,0.88,1,0.75)
        _EdgePx ("Edge width (pixels)", Float) = 1.0
    }
    SubShader
    {
        Tags { "Queue"="Transparent" "IgnoreProjector"="True" "RenderType"="Transparent" }
        Cull Off
        Lighting Off
        ZWrite Off
        ZTest LEqual
        Blend SrcAlpha OneMinusSrcAlpha

        Pass
        {
            CGPROGRAM
            #pragma vertex vert
            #pragma fragment frag
            #pragma multi_compile_instancing
            #include "UnityCG.cginc"
            #include "JarvisPanelEdge.cginc"
            ENDCG
        }
    }
}
