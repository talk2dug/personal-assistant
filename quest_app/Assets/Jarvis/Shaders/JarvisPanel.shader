// A panel background: translucent like Sprites/Default, but it writes depth, so whatever sits on a
// panel further away (its buttons, its text) is hidden behind a nearer panel instead of bleeding
// through it. The depth is nudged back (Offset) so the panel's own buttons and text, a millimetre
// in front of it, always win.
//
// The HUD look (Jack, 2026-10-26: "polished and movie or high end video game looking"): a crisp
// glowing edge, a soft inner glow and a faint top-lit gradient -- see JarvisPanelEdge.cginc, shared
// with Jarvis/PanelFront (buttons and everything that sits on a panel).
Shader "Jarvis/Panel"
{
    Properties
    {
        _Color ("Color", Color) = (1,1,1,1)
        _Edge ("Edge", Color) = (0.35,0.85,1,0.6)
        _EdgePx ("Edge width (pixels)", Float) = 1.2
    }
    SubShader
    {
        Tags { "Queue"="Transparent" "IgnoreProjector"="True" "RenderType"="Transparent" }
        Cull Off
        Lighting Off
        ZWrite On
        ZTest LEqual
        Offset 1, 1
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
