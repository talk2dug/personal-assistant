// The Jarvis HUD surface, shared by Jarvis/Panel (backgrounds) and Jarvis/PanelFront (buttons and
// everything on a panel): the flat colour, lit a little from the top, with a crisp edge line and a
// soft glow just inside it. Widths are in screen pixels (fwidth), so a far panel's edge is as sharp
// as a near one's and a long thin bar doesn't get fat edges on its short sides. A fully transparent
// quad (a hidden hit area) stays invisible: no edge.
#ifndef JARVIS_PANEL_EDGE
#define JARVIS_PANEL_EDGE

fixed4 _Color;
fixed4 _Edge;
float _EdgePx;

struct appdata { float4 vertex : POSITION; float2 uv : TEXCOORD0; UNITY_VERTEX_INPUT_INSTANCE_ID };
struct v2f { float4 pos : SV_POSITION; float2 uv : TEXCOORD0; UNITY_VERTEX_OUTPUT_STEREO };

v2f vert(appdata v)
{
    v2f o;
    UNITY_SETUP_INSTANCE_ID(v);
    UNITY_INITIALIZE_OUTPUT(v2f, o);
    UNITY_INITIALIZE_VERTEX_OUTPUT_STEREO(o);
    o.pos = UnityObjectToClipPos(v.vertex);
    o.uv = v.uv;
    return o;
}

fixed4 frag(v2f i) : SV_Target
{
    fixed4 c = _Color;
    float2 px = max(fwidth(i.uv), 1e-5);
    float2 d2 = min(i.uv, 1.0 - i.uv) / px;
    float d = min(d2.x, d2.y);                              // pixels to the nearest edge
    float edgeLine = saturate(_EdgePx + 0.5 - d);
    float glow = exp(-d / 9.0) * 0.45;
    float e = saturate(edgeLine + glow) * _Edge.a * step(0.01, c.a);
    // The edge takes the surface's own hue toward the accent, so a yellow sticky gets a warm rim.
    float3 rim = lerp(saturate(c.rgb * 1.8 + 0.12), _Edge.rgb, 0.55);
    c.rgb *= lerp(0.84, 1.12, i.uv.y);
    c.rgb = lerp(c.rgb, rim, e);
    c.a = max(c.a, e);
    return c;
}

#endif
