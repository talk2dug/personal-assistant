using UnityEngine;

/// Hands the scene's materials and font to the UI kit before anything builds UI.
[DefaultExecutionOrder(-1000)]
public class UiAssets : MonoBehaviour
{
    public Material panel, panelBack, line, text, video, hole, model;
    public Font font;

    void Awake()
    {
        Ui.PanelMat = panel;
        Ui.PanelBackMat = panelBack;
        Ui.HoleMat = hole;
        Ui.ModelMat = model;                       // Meta/Lit: the shader the glTF loader uses, kept in the build
        Ui.LineMat = line;
        Ui.TextMat = text;
        Ui.VideoMat = video;
        Ui.Font = font;
    }
}
