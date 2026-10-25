// A Studio part (StudioBench.cs): simple self-lit shading (no scene light needed), opaque for solids,
// see-through for holes (red, striped like Tinkercad) and ghosts (cyan reference boards). One shader,
// switched per material by the blend/zwrite properties. Lives in Resources so it ships in the build
// without a scene material referencing it.
Shader "Jarvis/StudioPart"
{
    Properties
    {
        _Color ("Color", Color) = (1,1,1,1)
        _Emit ("Highlight", Color) = (0,0,0,0)
        _Stripes ("Stripes", Float) = 0
        [Enum(UnityEngine.Rendering.BlendMode)] _SrcBlend ("Src", Float) = 1
        [Enum(UnityEngine.Rendering.BlendMode)] _DstBlend ("Dst", Float) = 0
        [Enum(Off,0,On,1)] _ZWrite ("ZWrite", Float) = 1
    }
    SubShader
    {
        Tags { "RenderType"="Opaque" "Queue"="Geometry" }
        Cull Off
        ZWrite [_ZWrite]
        ZTest LEqual
        Blend [_SrcBlend] [_DstBlend]

        Pass
        {
            CGPROGRAM
            #pragma vertex vert
            #pragma fragment frag
            #pragma multi_compile_instancing
            #include "UnityCG.cginc"

            fixed4 _Color;
            fixed4 _Emit;
            float _Stripes;

            struct appdata
            {
                float4 vertex : POSITION;
                float3 normal : NORMAL;
                UNITY_VERTEX_INPUT_INSTANCE_ID
            };
            struct v2f
            {
                float4 pos : SV_POSITION;
                float3 n : TEXCOORD0;
                float3 wp : TEXCOORD1;
                UNITY_VERTEX_OUTPUT_STEREO
            };

            v2f vert(appdata v)
            {
                v2f o;
                UNITY_SETUP_INSTANCE_ID(v);
                UNITY_INITIALIZE_OUTPUT(v2f, o);
                UNITY_INITIALIZE_VERTEX_OUTPUT_STEREO(o);
                o.pos = UnityObjectToClipPos(v.vertex);
                o.n = UnityObjectToWorldNormal(v.normal);
                o.wp = mul(unity_ObjectToWorld, v.vertex).xyz;
                return o;
            }

            fixed4 frag(v2f i, fixed facing : VFACE) : SV_Target
            {
                float3 n = normalize(i.n) * (facing > 0 ? 1.0 : -1.0);
                float3 l = normalize(float3(0.35, 0.85, -0.4));
                float d = saturate(dot(n, l));
                float3 rgb = _Color.rgb * (0.42 + 0.62 * d) + _Emit.rgb;
                float a = _Color.a;
                if (_Stripes > 0.5)
                {
                    float s = frac((i.wp.x + i.wp.y + i.wp.z) * 100.0);   // 10 mm diagonal stripes
                    a *= s < 0.5 ? 1.0 : 0.4;
                }
                return fixed4(rgb, a);
            }
            ENDCG
        }
    }
}
