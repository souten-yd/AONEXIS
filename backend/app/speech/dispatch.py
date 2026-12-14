"""Speech engine routing shared by Models and Companion."""
from app.speech import irodori, irodori_native

IRODORI_ENGINES = {
    irodori.ENGINE_ID: (irodori, "irodori"),
    irodori_native.ENGINE_ID: (irodori_native, "irodori_cpu"),
}
