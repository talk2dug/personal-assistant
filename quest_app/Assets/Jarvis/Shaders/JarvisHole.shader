// Where the video screen is: clears the eye buffer to transparent so the video underlay (a Meta
// compositor layer drawn behind the app) shows through. It writes depth like a panel, so anything
// nearer -- buttons, other panels, the pointer rays -- still draws over the video, and anything
// further away is hidden behind it. An overlay layer instead covered all of that (Jack, 2026-10-11:
// "I lose my touch controls when i have media playing").
Shader "Jarvis/Hole"
{
    Properties
    {
        _Color ("Unused (Ui.Quad sets it)", Color) = (0,0,0,0)
    }
    SubShader
    {
        Tags { "Queue"="Transparent" "IgnoreProjector"="True" "RenderType"="Transparent" }
        Cull Off
        Lighting Off
        ZWrite On
        ZTest LEqual
        Blend Off
        ColorMask RGBA

        Pass
        {
            CGPROGRAM
            #pragma vertex vert
            #pragma fragment frag
            #pragma multi_compile_instancing
            #include "UnityCG.cginc"

            struct appdata { float4 vertex : POSITION; UNITY_VERTEX_INPUT_INSTANCE_ID };
            struct v2f { float4 pos : SV_POSITION; UNITY_VERTEX_OUTPUT_STEREO };

            v2f vert(appdata v)
            {
                v2f o;
                UNITY_SETUP_INSTANCE_ID(v);
                UNITY_INITIALIZE_OUTPUT(v2f, o);
                UNITY_INITIALIZE_VERTEX_OUTPUT_STEREO(o);
                o.pos = UnityObjectToClipPos(v.vertex);
                return o;
            }

            fixed4 frag(v2f i) : SV_Target { return fixed4(0, 0, 0, 0); }
            ENDCG
        }
    }
}
