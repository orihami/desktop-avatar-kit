# vt_gl.py - draw the deformed mesh with OpenGL 1.1 through ctypes (no installs).
# Windows: opengl32.dll (always present). Linux (for previews): EGL + libOpenGL.
# Renders off-screen and reads the pixels back as premultiplied BGRA, top row first,
# ready for a per-pixel-alpha layered window (or a PNG).
import ctypes
import sys
from array import array

GL_TEXTURE_2D = 0x0DE1
GL_RGBA = 0x1908
GL_BGRA = 0x80E1
GL_UNSIGNED_BYTE = 0x1401
GL_FLOAT = 0x1406
GL_UNSIGNED_INT = 0x1405
GL_TRIANGLES = 0x0004
GL_LINEAR = 0x2601
GL_CLAMP = 0x2900
GL_TEXTURE_MAG_FILTER = 0x2800
GL_TEXTURE_MIN_FILTER = 0x2801
GL_TEXTURE_WRAP_S = 0x2802
GL_TEXTURE_WRAP_T = 0x2803
GL_BLEND = 0x0BE2
GL_ONE = 1
GL_ONE_MINUS_SRC_ALPHA = 0x0303
GL_COLOR_BUFFER_BIT = 0x4000
GL_VERTEX_ARRAY = 0x8074
GL_TEXTURE_COORD_ARRAY = 0x8078
GL_PROJECTION = 0x1701
GL_MODELVIEW = 0x1700
GL_TEXTURE = 0x1702
GL_PACK_ALIGNMENT = 0x0D05
GL_UNPACK_ALIGNMENT = 0x0CF5
GL_TEXTURE_ENV = 0x2300
GL_TEXTURE_ENV_MODE = 0x2200
GL_REPLACE = 0x1E01
GL_FRAMEBUFFER_EXT = 0x8D40
GL_RENDERBUFFER_EXT = 0x8D41
GL_COLOR_ATTACHMENT0_EXT = 0x8CE0
GL_FRAMEBUFFER_COMPLETE_EXT = 0x8CD5
GL_RGBA8 = 0x8058


class _Ctx:
    """Platform GL context; after init, self.gl is the GL library."""

    def __init__(self, w, h):
        self.fbo = False
        if sys.platform == "win32":
            self._win(w, h)
        else:
            self._egl(w, h)

    # --- Linux (preview) -----------------------------------------------------
    def _egl(self, w, h):
        egl = ctypes.CDLL("libEGL.so.1")
        egl.eglGetDisplay.restype = ctypes.c_void_p
        egl.eglGetDisplay.argtypes = [ctypes.c_void_p]
        egl.eglChooseConfig.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_void_p),
                                        ctypes.c_int, ctypes.POINTER(ctypes.c_int)]
        egl.eglCreatePbufferSurface.restype = ctypes.c_void_p
        egl.eglCreatePbufferSurface.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]
        egl.eglCreateContext.restype = ctypes.c_void_p
        egl.eglCreateContext.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]
        egl.eglMakeCurrent.argtypes = [ctypes.c_void_p] * 4
        egl.eglInitialize.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
        dpy = egl.eglGetDisplay(None)
        if not dpy or not egl.eglInitialize(dpy, None, None):
            # no X display: Mesa's surfaceless platform
            egl.eglGetPlatformDisplay.restype = ctypes.c_void_p
            egl.eglGetPlatformDisplay.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p]
            dpy = egl.eglGetPlatformDisplay(0x31DD, None, None)
            if not dpy or not egl.eglInitialize(dpy, None, None):
                raise RuntimeError("eglInitialize failed")
        attrs = (ctypes.c_int * 15)(0x3033, 0x0001, 0x3024, 8, 0x3023, 8, 0x3022, 8, 0x3021, 8, 0x3040, 0x0008, 0x3038, 0, 0)
        cfg = ctypes.c_void_p(); n = ctypes.c_int()
        egl.eglChooseConfig(dpy, attrs, ctypes.byref(cfg), 1, ctypes.byref(n))
        if n.value < 1:
            raise RuntimeError("no EGL config")
        surf = egl.eglCreatePbufferSurface(dpy, cfg, (ctypes.c_int * 5)(0x3057, w, 0x3056, h, 0x3038))
        egl.eglBindAPI(0x30A2)  # EGL_OPENGL_API
        ctx = egl.eglCreateContext(dpy, cfg, None, None)
        if not ctx or not egl.eglMakeCurrent(dpy, surf, surf, ctx):
            raise RuntimeError("EGL context failed")
        self.gl = ctypes.CDLL("libOpenGL.so.0")
        self._keep = (egl, dpy, surf, ctx)

    # --- Windows ---------------------------------------------------------------
    def _win(self, w, h):
        from ctypes import wintypes as wt
        u32, g32 = ctypes.windll.user32, ctypes.windll.gdi32
        gl = ctypes.windll.opengl32
        self.gl = gl

        class PFD(ctypes.Structure):
            _fields_ = [("nSize", wt.WORD), ("nVersion", wt.WORD), ("dwFlags", wt.DWORD), ("iPixelType", ctypes.c_ubyte),
                        ("cColorBits", ctypes.c_ubyte), ("cRedBits", ctypes.c_ubyte), ("cRedShift", ctypes.c_ubyte),
                        ("cGreenBits", ctypes.c_ubyte), ("cGreenShift", ctypes.c_ubyte), ("cBlueBits", ctypes.c_ubyte),
                        ("cBlueShift", ctypes.c_ubyte), ("cAlphaBits", ctypes.c_ubyte), ("cAlphaShift", ctypes.c_ubyte),
                        ("cAccumBits", ctypes.c_ubyte), ("cAccumRedBits", ctypes.c_ubyte), ("cAccumGreenBits", ctypes.c_ubyte),
                        ("cAccumBlueBits", ctypes.c_ubyte), ("cAccumAlphaBits", ctypes.c_ubyte), ("cDepthBits", ctypes.c_ubyte),
                        ("cStencilBits", ctypes.c_ubyte), ("cAuxBuffers", ctypes.c_ubyte), ("iLayerType", ctypes.c_ubyte),
                        ("bReserved", ctypes.c_ubyte), ("dwLayerMask", wt.DWORD), ("dwVisibleMask", wt.DWORD),
                        ("dwDamageMask", wt.DWORD)]

        u32.CreateWindowExW.restype = wt.HWND
        u32.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int,
                                        ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
        u32.GetDC.restype = wt.HDC
        u32.GetDC.argtypes = [wt.HWND]
        g32.ChoosePixelFormat.argtypes = [wt.HDC, ctypes.POINTER(PFD)]
        g32.SetPixelFormat.argtypes = [wt.HDC, ctypes.c_int, ctypes.POINTER(PFD)]
        gl.wglCreateContext.restype = ctypes.c_void_p
        gl.wglCreateContext.argtypes = [wt.HDC]
        gl.wglMakeCurrent.argtypes = [wt.HDC, ctypes.c_void_p]
        gl.wglGetProcAddress.restype = ctypes.c_void_p
        gl.wglGetProcAddress.argtypes = [ctypes.c_char_p]

        def make(dc, flags, bits):
            pfd = PFD()
            pfd.nSize, pfd.nVersion, pfd.dwFlags = ctypes.sizeof(PFD), 1, flags
            pfd.cColorBits, pfd.cAlphaBits = bits, 8
            fmt = g32.ChoosePixelFormat(dc, ctypes.byref(pfd))
            if not fmt or not g32.SetPixelFormat(dc, fmt, ctypes.byref(pfd)):
                return None
            ctx = gl.wglCreateContext(dc)
            if not ctx or not gl.wglMakeCurrent(dc, ctx):
                return None
            return ctx

        # 1) a hidden window's context + framebuffer object (GPU, fast)
        hwnd = u32.CreateWindowExW(0, "STATIC", "vt-gl", 0, 0, 0, 16, 16, None, None, None, None)
        dc = u32.GetDC(hwnd)
        ctx = make(dc, 0x4 | 0x20 | 0x1, 32)  # DRAW_TO_WINDOW | SUPPORT_OPENGL | DOUBLEBUFFER
        if ctx:
            names = ("glGenFramebuffersEXT", "glBindFramebufferEXT", "glGenRenderbuffersEXT", "glBindRenderbufferEXT",
                     "glRenderbufferStorageEXT", "glFramebufferRenderbufferEXT", "glCheckFramebufferStatusEXT")
            ptrs = [gl.wglGetProcAddress(n.encode()) for n in names]
            if all(ptrs):
                F = ctypes.WINFUNCTYPE
                genfb = F(None, ctypes.c_int, ctypes.POINTER(ctypes.c_uint))(ptrs[0])
                bindfb = F(None, ctypes.c_uint, ctypes.c_uint)(ptrs[1])
                genrb = F(None, ctypes.c_int, ctypes.POINTER(ctypes.c_uint))(ptrs[2])
                bindrb = F(None, ctypes.c_uint, ctypes.c_uint)(ptrs[3])
                store = F(None, ctypes.c_uint, ctypes.c_uint, ctypes.c_int, ctypes.c_int)(ptrs[4])
                attach = F(None, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint)(ptrs[5])
                status = F(ctypes.c_uint, ctypes.c_uint)(ptrs[6])
                fb, rb = ctypes.c_uint(), ctypes.c_uint()
                genfb(1, ctypes.byref(fb)); bindfb(GL_FRAMEBUFFER_EXT, fb.value)
                genrb(1, ctypes.byref(rb)); bindrb(GL_RENDERBUFFER_EXT, rb.value)
                store(GL_RENDERBUFFER_EXT, GL_RGBA8, w, h)
                attach(GL_FRAMEBUFFER_EXT, GL_COLOR_ATTACHMENT0_EXT, GL_RENDERBUFFER_EXT, rb.value)
                if status(GL_FRAMEBUFFER_EXT) == GL_FRAMEBUFFER_COMPLETE_EXT:
                    self.fbo = True
                    self.mode = "gpu-fbo"
                    self._keep = (hwnd, dc, ctx, genfb, bindfb, fb, rb)
                    return
        # 2) fallback: software OpenGL drawing into a memory bitmap
        sdc = u32.GetDC(None)
        mdc = g32.CreateCompatibleDC(sdc)

        class BIH(ctypes.Structure):
            _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG), ("biPlanes", wt.WORD),
                        ("biBitCount", wt.WORD), ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
                        ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD),
                        ("biClrImportant", wt.DWORD)]
        bih = BIH(ctypes.sizeof(BIH), w, h, 1, 32, 0, 0, 0, 0, 0, 0)
        bits = ctypes.c_void_p()
        g32.CreateDIBSection.restype = wt.HBITMAP
        g32.CreateDIBSection.argtypes = [wt.HDC, ctypes.c_void_p, wt.UINT, ctypes.POINTER(ctypes.c_void_p), wt.HANDLE, wt.DWORD]
        g32.CreateCompatibleDC.restype = wt.HDC
        g32.CreateCompatibleDC.argtypes = [wt.HDC]
        g32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
        bmp = g32.CreateDIBSection(mdc, ctypes.byref(bih), 0, ctypes.byref(bits), None, 0)
        g32.SelectObject(mdc, bmp)
        ctx = make(mdc, 0x8 | 0x20 | 0x10, 32)  # DRAW_TO_BITMAP | SUPPORT_OPENGL | SUPPORT_GDI
        if not ctx:
            raise RuntimeError("OpenGL is not available")
        self.mode = "software-bitmap"
        self._keep = (mdc, bmp, bits, ctx)


class Renderer:
    """Draws the rig mesh: crop (x0, y0, x1, y1) in texture px -> out_w x out_h pixels."""

    def __init__(self, tex_rgba_premul, tex_size, tris, crop, out_w, out_h):
        self.w, self.h = out_w, out_h
        self.ctx = _Ctx(out_w, out_h)
        gl = self.gl = self.ctx.gl
        gl.glViewport(0, 0, out_w, out_h)
        gl.glMatrixMode(GL_PROJECTION)
        gl.glLoadIdentity()
        x0, y0, x1, y1 = crop
        # bottom of the GL framebuffer = top of the picture -> glReadPixels gives top row first
        gl.glOrtho.argtypes = [ctypes.c_double] * 6
        gl.glOrtho(x0, x1, y0, y1, -1.0, 1.0)
        gl.glMatrixMode(GL_TEXTURE)
        gl.glLoadIdentity()
        gl.glScaled.argtypes = [ctypes.c_double] * 3
        gl.glScaled(1.0 / tex_size, 1.0 / tex_size, 1.0)  # texture coords in texture px
        gl.glMatrixMode(GL_MODELVIEW)
        gl.glLoadIdentity()
        tid = ctypes.c_uint()
        gl.glGenTextures(1, ctypes.byref(tid))
        gl.glBindTexture(GL_TEXTURE_2D, tid.value)
        gl.glPixelStorei(GL_UNPACK_ALIGNMENT, 1)
        gl.glPixelStorei(GL_PACK_ALIGNMENT, 1)
        gl.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR)
        gl.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR)
        gl.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP)
        gl.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP)
        self._tex = ctypes.create_string_buffer(bytes(tex_rgba_premul), len(tex_rgba_premul))
        gl.glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA, tex_size, tex_size, 0, GL_RGBA, GL_UNSIGNED_BYTE, self._tex)
        gl.glTexEnvi(GL_TEXTURE_ENV, GL_TEXTURE_ENV_MODE, 0x2100)  # GL_MODULATE: glColor fades (premultiplied)
        gl.glColor4f.argtypes = [ctypes.c_float] * 4
        gl.glTexCoord2f.argtypes = [ctypes.c_float] * 2
        gl.glVertex2f.argtypes = [ctypes.c_float] * 2
        self.base_tex = tid.value
        self.tex_size = tex_size
        self.clip_tex = None
        self.clip_size = 0
        gl.glEnable(GL_TEXTURE_2D)
        gl.glEnable(GL_BLEND)
        gl.glBlendFunc(GL_ONE, GL_ONE_MINUS_SRC_ALPHA)  # premultiplied alpha
        gl.glClearColor.argtypes = [ctypes.c_float] * 4
        gl.glClearColor(0.0, 0.0, 0.0, 0.0)
        gl.glEnableClientState(GL_VERTEX_ARRAY)
        gl.glEnableClientState(GL_TEXTURE_COORD_ARRAY)
        self.tris = tris
        self.ntri = len(tris)
        self._tris_buf = (ctypes.c_uint * len(tris)).from_buffer(tris)
        self.pixels = ctypes.create_string_buffer(out_w * out_h * 4)

    def set_uv(self, rest):
        self._uv = (ctypes.c_float * len(rest)).from_buffer(rest)
        self.gl.glTexCoordPointer(2, GL_FLOAT, 0, self._uv)

    def _tex_matrix(self, size):
        gl = self.gl
        gl.glMatrixMode(GL_TEXTURE)
        gl.glLoadIdentity()
        gl.glScaled(1.0 / size, 1.0 / size, 1.0)
        gl.glMatrixMode(GL_MODELVIEW)

    def set_clip_frame(self, rgba_premul, size):
        """Upload one action-clip frame (size x size premultiplied RGBA)."""
        gl = self.gl
        if self.clip_tex is None:
            tid = ctypes.c_uint()
            gl.glGenTextures(1, ctypes.byref(tid))
            self.clip_tex = tid.value
        gl.glBindTexture(GL_TEXTURE_2D, self.clip_tex)
        buf = ctypes.c_char_p(rgba_premul)
        if self.clip_size != size:
            gl.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR)
            gl.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR)
            gl.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP)
            gl.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP)
            gl.glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA, size, size, 0, GL_RGBA, GL_UNSIGNED_BYTE, buf)
            self.clip_size = size
        else:
            gl.glTexSubImage2D(GL_TEXTURE_2D, 0, 0, 0, size, size, GL_RGBA, GL_UNSIGNED_BYTE, buf)

    def draw(self, verts, base_alpha=1.0, clip_rect=None, clip_alpha=0.0, offset=(0.0, 0.0)):
        """Draw the mesh (fading by base_alpha) and, on top, the current clip frame
        as a quad at clip_rect (x0, y0, x1, y1 in texture px) fading by clip_alpha.
        offset shifts everything (texture px), e.g. for a hop."""
        gl = self.gl
        gl.glClear(GL_COLOR_BUFFER_BIT)
        gl.glMatrixMode(GL_MODELVIEW)
        gl.glLoadIdentity()
        gl.glTranslated.argtypes = [ctypes.c_double] * 3
        gl.glTranslated(offset[0], offset[1], 0.0)
        if base_alpha > 0.003:
            gl.glBindTexture(GL_TEXTURE_2D, self.base_tex)
            self._tex_matrix(self.tex_size)
            gl.glColor4f(base_alpha, base_alpha, base_alpha, base_alpha)
            vbuf = (ctypes.c_float * len(verts)).from_buffer(verts)
            gl.glVertexPointer(2, GL_FLOAT, 0, vbuf)
            gl.glEnableClientState(GL_VERTEX_ARRAY)
            gl.glEnableClientState(GL_TEXTURE_COORD_ARRAY)
            gl.glDrawElements(GL_TRIANGLES, self.ntri, GL_UNSIGNED_INT, self._tris_buf)
        if clip_rect is not None and clip_alpha > 0.003 and self.clip_tex is not None:
            gl.glDisableClientState(GL_VERTEX_ARRAY)
            gl.glDisableClientState(GL_TEXTURE_COORD_ARRAY)
            gl.glBindTexture(GL_TEXTURE_2D, self.clip_tex)
            self._tex_matrix(1.0)
            gl.glColor4f(clip_alpha, clip_alpha, clip_alpha, clip_alpha)
            x0, y0, x1, y1 = clip_rect
            gl.glBegin(0x0007)  # GL_QUADS
            gl.glTexCoord2f(0.0, 0.0); gl.glVertex2f(x0, y0)
            gl.glTexCoord2f(1.0, 0.0); gl.glVertex2f(x1, y0)
            gl.glTexCoord2f(1.0, 1.0); gl.glVertex2f(x1, y1)
            gl.glTexCoord2f(0.0, 1.0); gl.glVertex2f(x0, y1)
            gl.glEnd()
            gl.glEnableClientState(GL_VERTEX_ARRAY)
            gl.glEnableClientState(GL_TEXTURE_COORD_ARRAY)
        gl.glFinish()
        gl.glReadPixels(0, 0, self.w, self.h, GL_BGRA, GL_UNSIGNED_BYTE, self.pixels)
        return self.pixels
