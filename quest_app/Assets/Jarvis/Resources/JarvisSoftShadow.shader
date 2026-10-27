// The soft shadow a floating metal print casts on the wall behind it (WallArt.cs): a rounded rectangle
// that fades out over _Feather (in UV units of the quad), drawn over passthrough. With the print standing
// an inch off the wall this is most of what reads as "floating".
Shader "Jarvis/SoftShadow"
{
    Properties
    {
        _Color ("Color", Color) = (0, 0, 0, 0.5)
        _Inner ("Solid part (half size, uv)", Vector) = (0.38, 0.38, 0, 0)
        _Feather ("Feather (uv)", Float) = 0.12
    }
    SubShader
    {
        Tags { "Queue"="Transparent" "RenderType"="Transparent" "IgnoreProjector"="True" }
        ZWrite Off
        Cull Off
        Blend SrcAlpha OneMinusSrcAlpha
        Pass
        {
            CGPROGRAM
            #pragma vertex vert
            #pragma fragment frag
            #pragma multi_compile_instancing
            #include "UnityCG.cginc"

            fixed4 _Color;
            float4 _Inner;
            float _Feather;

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
                float2 p = abs(i.uv - 0.5);
                float2 q = max(p - _Inner.xy, 0.0);
                float d = length(q);                                   // distance outside the solid core
                float a = 1.0 - smoothstep(0.0, _Feather, d);
                return fixed4(_Color.rgb, _Color.a * a * a);
            }
            ENDCG
        }
    }
}
