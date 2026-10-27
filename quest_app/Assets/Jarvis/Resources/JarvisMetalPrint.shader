// A metal print on his wall (WallArt.cs). Jack, 2026-10-26: "We also must make sure they look like metal
// prints. They need to reflect the light correctly." -- and he'll film walking around them for reels, so
// the light has to MOVE across the surface as the headset moves.
//
// Dye-sublimated aluminium with a white base and a gloss coat: the picture stays saturated, and a clear
// coat over it reflects the room. Passthrough can't be sampled for reflections, so the room is modelled:
//   * two light sources fixed in the world (a ceiling fixture in front of and above the wall, a window to
//     one side, set by WallArt from where the wall is) -> sharp specular highlights that slide across the
//     print as he moves, the thing that sells "metal";
//   * a soft environment -- bright above, dim below -- seen in the reflection, stronger at glancing angles
//     (Fresnel), so tilting your view across it washes it with sheen like the real thing.
// _Finish: 0 gloss (default, his choice), 1 matte/satin (broad dull highlight), 2 brushed (clear base:
// light areas show aluminium, highlights stretch sideways along the grain).
Shader "Jarvis/MetalPrint"
{
    Properties
    {
        _MainTex ("Art", 2D) = "white" {}
        _UV ("Art window (u0, v0 top, u1, v1)", Vector) = (0,0,1,1)
        _Ready ("Has art", Float) = 0
        _Finish ("Finish 0 gloss 1 matte 2 brushed", Float) = 0
        _Light1 ("Ceiling light (world)", Vector) = (0, 2.4, 1, 0)
        _Light2 ("Window light (world)", Vector) = (2, 1.6, 1, 0)
        _Shimmer ("Placeholder phase", Float) = 0
    }
    SubShader
    {
        Tags { "Queue"="Geometry" "RenderType"="Opaque" }
        Cull Back
        Pass
        {
            CGPROGRAM
            #pragma vertex vert
            #pragma fragment frag
            #pragma multi_compile_instancing
            #include "UnityCG.cginc"

            sampler2D _MainTex;
            float4 _UV, _Light1, _Light2;
            float _Ready, _Finish, _Shimmer;

            struct appdata { float4 vertex : POSITION; float2 uv : TEXCOORD0; UNITY_VERTEX_INPUT_INSTANCE_ID };
            struct v2f
            {
                float4 pos : SV_POSITION; float2 uv : TEXCOORD0; float3 wp : TEXCOORD1;
                float3 n : TEXCOORD2; float3 t : TEXCOORD3;
                UNITY_VERTEX_OUTPUT_STEREO
            };

            v2f vert(appdata v)
            {
                v2f o;
                UNITY_SETUP_INSTANCE_ID(v);
                UNITY_INITIALIZE_OUTPUT(v2f, o);
                UNITY_INITIALIZE_VERTEX_OUTPUT_STEREO(o);
                o.pos = UnityObjectToClipPos(v.vertex);
                o.uv = v.uv;
                o.wp = mul(unity_ObjectToWorld, v.vertex).xyz;
                o.n = normalize(UnityObjectToWorldNormal(float3(0, 0, -1)));     // Jarvis quads face local -z
                o.t = normalize(mul((float3x3)unity_ObjectToWorld, float3(1, 0, 0)));
                return o;
            }

            float lum(float3 c) { return dot(c, float3(0.299, 0.587, 0.114)); }

            fixed4 frag(v2f i) : SV_Target
            {
                // The art: this panel's window of the picture (v measured from the top).
                float vimg = lerp(_UV.y, _UV.w, 1.0 - i.uv.y);
                float2 tuv = float2(lerp(_UV.x, _UV.z, i.uv.x), 1.0 - vimg);
                float3 base = tex2D(_MainTex, tuv).rgb;
                if (_Ready < 0.5)
                {
                    // Waiting for the render: brushed-grey blank with a slow sheen running across it.
                    float sweep = smoothstep(0.0, 0.25, 0.25 - abs(frac(i.uv.x * 0.6 + i.uv.y * 0.3 - _Shimmer) - 0.5));
                    base = float3(0.55, 0.57, 0.6) + sweep * 0.25;
                }
                // Sublimation on a white gloss base: a touch more contrast and saturation than paper.
                base = saturate((base - 0.5) * 1.06 + 0.5);
                float l = lum(base);
                base = saturate(lerp(l.xxx, base, 1.08));

                float3 N = normalize(i.n);
                float3 V = normalize(_WorldSpaceCameraPos - i.wp);
                float3 R = reflect(-V, N);
                float ndv = saturate(dot(N, V));
                float fres = 0.04 + 0.96 * pow(1.0 - ndv, 5.0);

                // The room in the reflection: bright ceiling, dim floor.
                float up = saturate(R.y * 0.5 + 0.5);
                float3 env = lerp(float3(0.10, 0.10, 0.11), float3(1.0, 0.98, 0.95), up * up);

                float3 L1 = normalize(_Light1.xyz - i.wp);
                float3 L2 = normalize(_Light2.xyz - i.wp);
                float sharp = _Finish > 0.5 && _Finish < 1.5 ? 18.0 : 260.0;
                float r1 = saturate(dot(R, L1));
                float r2 = saturate(dot(R, L2));
                if (_Finish > 1.5)
                {
                    // Brushed: the grain runs along the panel's width, so highlights stretch that way.
                    float3 T = normalize(i.t);
                    float3 Rs = normalize(R - T * dot(R, T) * 0.85);
                    r1 = saturate(dot(Rs, normalize(L1 - T * dot(L1, T) * 0.85)));
                    r2 = saturate(dot(Rs, normalize(L2 - T * dot(L2, T) * 0.85)));
                    base = lerp(base, base * float3(0.86, 0.88, 0.9) + 0.06, smoothstep(0.55, 1.0, l));
                }
                float spec = pow(r1, sharp) * 1.5 + pow(r2, sharp * 0.6) * 0.75;
                float gloss = _Finish > 0.5 && _Finish < 1.5 ? 0.22 : 1.0;

                float3 col = base * (0.86 + 0.14 * saturate(dot(N, L1)));       // a little falloff from the ceiling
                col += env * fres * (0.55 * gloss + 0.08);
                col += spec * gloss * float3(1.0, 0.99, 0.96);
                return fixed4(col, 1);
            }
            ENDCG
        }
    }
}
