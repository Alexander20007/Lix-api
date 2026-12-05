"""
Backend extrator de streams - Playerflix + Supabase
Suporta: WatchPlay, VIP Player
"""

import os
import re
import time
import urllib.parse
import requests
from flask import Flask, jsonify, request, Response, render_template
from flask_cors import CORS

# Carrega .env antes de importar o cliente, pois ele lê as variáveis
# de ambiente durante a inicialização do módulo.
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from app import supabase_client as sb

app = Flask(__name__)
CORS(app)

USER_AGENT = (
    "Mozilla/5.0 (Linux; Android 14; TECNO KI5k) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/153.0.8010.36 Mobile Safari/537.36"
)

BASE_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept-Language": "pt-BR,pt;q=0.9",
}

CACHE_TTL = 15

NOMES_SERVIDORES = {
    "VIP Player": "ALX1",
    "Embed Play": "ALX2",
    "Premium": "ALX3",
    "WatchPlay": "ALX4", 
}

NOMES_REVERSOS = {v: k for k, v in NOMES_SERVIDORES.items()}

def http_get(url, extra_headers=None, timeout=15):
    headers = BASE_HEADERS.copy()
    if extra_headers:
        headers.update(extra_headers)
    r = requests.get(url, headers=headers, timeout=timeout)
    r.raise_for_status()
    return r

def http_post(url, data=None, extra_headers=None, timeout=15):
    headers = BASE_HEADERS.copy()
    if extra_headers:
        headers.update(extra_headers)
    r = requests.post(url, headers=headers, data=data, timeout=timeout)
    r.raise_for_status()
    return r

def buscar_servidores(tipo, id_, season=None, episode=None):
    playerflix = sb.get_provider_url("playerflix")
    if tipo == "movie":
        path = f"filme/{id_}"
    else:
        path = f"serie/{id_}"
    season_param = season if season is not None else "null"
    episode_param = episode if episode is not None else "null"
    api_url = f"{playerflix}/inc/Ajax.php?type={tipo}&id={id_}&season={season_param}&episode={episode_param}"
    r = http_get(api_url, {
        "Referer": f"{playerflix}/{path}",
        "Origin": playerflix,
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "X-Requested-With": "XMLHttpRequest",
    })
    data = r.json()
    if not data.get("status"):
        raise Exception("API playerflix retornou status=false")
    resultado = data["data"]

    # WatchPlay independente: alguns retornos do Playerflix nao incluem
    # esta opcao no AJAX. Para series, a rota abaixo usa o formato de episodio
    # (TMDB / temporada / episodio); a validacao real da rota e feita ao abrir
    # o embed, sem recorrer a outro servidor.
    options = resultado.setdefault("options", [])
    if tipo == "movie":
        watchplay_embed = f"https://v2.watchplay.shop/movie/{id_}"
    else:
        if season is None or episode is None:
            watchplay_embed = None
        else:
            watchplay_embed = (
                f"https://v2.watchplay.shop/tv/{id_}/{season}/{episode}"
            )

    if watchplay_embed and not any(
        str(o.get("label", "")).strip().lower() == "watchplay"
        for o in options
    ):
        options.append({
            "label": "WatchPlay",
            "budget": "manual",
            "embed": watchplay_embed,
        })

    return resultado

def extrair_m3u8(embed_url):
    playerflix = sb.get_provider_url("playerflix")
    if "embedplayer2.xyz" in embed_url or "embedplayer1.xyz" in embed_url:
        embed_id = embed_url.rstrip("/").split("/")[-1]
        base = embed_url.split("/video/")[0]
        api_url = f"{base}/player/index.php?data={embed_id}&do=getVideo"
        r = http_post(
            api_url,
            data=f"hash={embed_id}&r={base}/",
            extra_headers={
                "Referer": f"{base}/",
                "Origin": base,
                "Accept": "application/json, text/javascript, */*; q=0.01",
                "Content-Type": "application/x-www-form-urlencoded",
                "X-Requested-With": "XMLHttpRequest",
            }
        )
        data = r.json()
        m3u8 = data.get("securedLink") or data.get("videoSource")
        expires_match = re.search(r'expires=(\d+)', m3u8)
        expires_at = int(expires_match.group(1)) if expires_match else None
        return m3u8, expires_at

    if "v1.watchplay.shop" in embed_url:
        embed_url = embed_url.replace("v1.watchplay.shop", "v2.watchplay.shop")
    referer_watchplay = "https://v2.watchplay.shop/"
    r = http_get(embed_url, {
        "Referer": referer_watchplay,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    })
    match = re.search(r'url:\s*["\']([^"\']+)["\']', r.text)
    if not match:
        raise Exception("M3U8 nao encontrado no HTML do embed")
    m3u8 = match.group(1).replace("\\/", "/")
    expires_match = re.search(r'expires=(\d+)', m3u8)
    expires_at = int(expires_match.group(1)) if expires_match else None
    return m3u8, expires_at

@app.route("/player")
def player_local():
    return render_template("player.html")


@app.route("/")
def home():
    return jsonify({
        "status": "online",
        "servico": "Extrator de Streams",
        "servidores_suportados": ["WatchPlay", "VIP Player"],
        "endpoints": [
            "GET /api/stream/movie/<id>                 -> filme (auto)",
            "GET /api/stream/tv/<id>/<s>/<e>            -> serie (auto)",
            "GET /api/servers/movie/<id>                -> lista servidores filme",
            "GET /api/servers/tv/<id>/<s>/<e>           -> lista servidores serie",
            "GET /api/proxy?url=...                      -> proxy padrão (WatchPlay)",
            "GET /api/proxy/vip?url=...                  -> proxy exclusivo VIP Player",
            "GET /api/teste-bloqueio                     -> teste de bloqueio de IP",
        ]
    })

@app.route("/api/servers/movie/<id_>")
def servers_movie(id_):
    return _listar_servidores("movie", id_)

@app.route("/api/servers/tv/<id_>/<season>/<episode>")
def servers_tv(id_, season, episode):
    return _listar_servidores("tv", id_, season, episode)

def _listar_servidores(tipo, id_, season=None, episode=None):
    try:
        data = buscar_servidores(tipo, id_, season, episode)
        options = data.get("options", [])
        
        servidores_formatados = []
        for o in options:
            nome_original = o.get("label")
            novo_nome = NOMES_SERVIDORES.get(nome_original, nome_original)
            servidores_formatados.append({
                "label": novo_nome,
                "budget": o.get("budget"),
                "embed": o.get("embed"),
                "nome_original": nome_original
            })
            
        return jsonify({
            "status": True,
            "titulo": data.get("title"),
            "id": id_,
            "tipo": tipo,
            "temporada": season,
            "episodio": episode,
            "servidores": servidores_formatados,
        })
    except Exception as e:
        return jsonify({"erro": str(e)}), 500
@app.route("/api/stream/movie/<id_>")
def stream_movie(id_):
    return _extrair_stream("movie", id_)

@app.route("/api/stream/tv/<id_>/<season>/<episode>")
def stream_tv(id_, season, episode):
    return _extrair_stream("tv", id_, season, episode)

def _extrair_stream(tipo, id_, season=None, episode=None):
    try:
        servidor_escolhido = request.args.get("servidor")

        if servidor_escolhido in NOMES_REVERSOS:
            servidor_escolhido = NOMES_REVERSOS[servidor_escolhido]

        cache_key = f"stream:v4:{tipo}:{id_}:{season}:{episode}:{servidor_escolhido or 'auto'}"

        cached = sb.cache_get(cache_key)
        if cached:
            cached["cache"] = True
            return jsonify(cached)

        data = buscar_servidores(tipo, id_, season, episode)
        options = data.get("options", [])
        if not options:
            return jsonify({"erro": "Nenhum servidor disponivel"}), 404

        candidatos = []

        if servidor_escolhido:
            escolhido = next(
                (o for o in options if o.get("label") == servidor_escolhido),
                None
            )
            if not escolhido:
                return jsonify({
                    "erro": f"Servidor '{servidor_escolhido}' nao encontrado",
                    "disponiveis": [o.get("label") for o in options],
                }), 404
            # Escolha explicita: nunca recorrer a outro servidor.
            candidatos = [escolhido]
        else:
            candidatos = [o for o in options if o.get("budget") == "success"]
            if not candidatos:
                candidatos = options

        escolhido = None
        m3u8 = None
        expires_at = None
        ultimo_erro = None
        tentados = []

        for cand in candidatos:
            label_original = cand.get("label")
            tentados.append(NOMES_SERVIDORES.get(label_original, label_original))
            try:
                m3u8, expires_at = extrair_m3u8(cand["embed"])
                escolhido = cand
                break
            except Exception as e:
                ultimo_erro = str(e)
                print(f"[WARN] Falha ao extrair de {label_original}: {e}")
                continue

        if not escolhido or not m3u8:
            return jsonify({
                "erro": "Nao foi possivel extrair M3U8 de nenhum servidor",
                "ultimo_erro": ultimo_erro,
                "servidores_tentados": tentados,
            }), 500

        nome_escolhido = NOMES_SERVIDORES.get(escolhido.get("label"), escolhido.get("label"))

        resultado = {
            "status": True,
            "titulo": data.get("title"),
            "id": id_,
            "tipo": tipo,
            "servidor": nome_escolhido,
            "embed": escolhido.get("embed"),
            "m3u8": m3u8,
            "expires_at": expires_at,
            "servidores_disponiveis": [
                {"label": NOMES_SERVIDORES.get(o.get("label"), o.get("label")), "budget": o.get("budget")}
                for o in options
            ],
            "servidores_tentados": tentados,
        }

        if tipo == "tv":
            resultado["temporada"] = season
            resultado["episodio"] = episode
            ne = data.get("next_episode")
            if ne:
                resultado["proximo_episodio"] = {
                    "season": ne.get("season_number"),
                    "episode": ne.get("episode_number"),
                    "title": ne.get("title"),
                }

        ttl_final = CACHE_TTL
        if expires_at:
            segundos_restantes = expires_at - int(time.time())
            ttl_final = max(5, min(CACHE_TTL, segundos_restantes - 60))

        try:
            sb.cache_set(cache_key, resultado, ttl_seconds=ttl_final)
        except Exception as cache_err:
            print(f"[WARN] Falha ao salvar cache: {cache_err}")

        return jsonify(resultado)

    except Exception as e:
        return jsonify({"erro": str(e), "tipo": tipo, "id": id_}), 500

      

@app.route("/api/proxy")
def proxy():
    url = request.args.get("url")
    referer = request.args.get("referer", "https://v2.watchplay.shop/")
    if not url:
        return "Faltando parametro ?url=", 400

    try:
        extra_headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Referer": "https://v2.watchplay.shop/",
            "Origin": "https://v2.watchplay.shop",
            "Accept": "*/*",
            "Accept-Language": "pt-BR,pt;q=0.9",
            "Sec-Fetch-Dest": "empty",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Site": "cross-site",
        }

        r = http_get(url, extra_headers, timeout=20)
        content_type = r.headers.get("Content-Type", "application/octet-stream")
        is_m3u8 = "#EXTM3U" in r.text[:300] or ".m3u8" in url

        if is_m3u8:
            host = request.host_url.rstrip("/")
            if "onrender.com" in host and host.startswith("http://"):
                host = host.replace("http://", "https://")

            parsed = urllib.parse.urlparse(url)
            base_dir = url.rsplit("/", 1)[0] if "/" in url else url

            def resolver(rel):
                if rel.startswith(("http://", "https://")):
                    return rel
                if rel.startswith("//"):
                    return f"{parsed.scheme}:{rel}"
                if rel.startswith("/"):
                    return f"{parsed.scheme}://{parsed.netloc}{rel}"
                return f"{base_dir}/{rel}"

            def proxify(u):
                enc = urllib.parse.quote(u, safe='')
                ref = urllib.parse.quote(referer, safe='')
                return f"{host}/api/proxy?url={enc}&referer={ref}"

            linhas = []
            for linha in r.text.splitlines():
                linha_stripped = linha.strip()
                if not linha_stripped:
                    linhas.append(linha)
                    continue
                if 'URI="' in linha_stripped:
                    def repl_uri(m):
                        return f'URI="{proxify(resolver(m.group(1)))}"'
                    linhas.append(re.sub(r'URI="([^"]+)"', repl_uri, linha))
                    continue
                if linha_stripped.startswith("#"):
                    linhas.append(linha)
                    continue
                linhas.append(proxify(resolver(linha_stripped)))

            return Response(
                "\n".join(linhas),
                content_type="application/vnd.apple.mpegurl"
            )

        return Response(r.content, content_type=content_type)

    except Exception as e:
        return jsonify({"erro_proxy": str(e), "url_tentada": url}), 500

@app.route("/api/proxy/vip")
def proxy_vip():
    url = request.args.get("url")
    referer = request.args.get("referer", "https://embedplayer2.xyz/")
    if not url:
        return "Faltando parametro ?url=", 400

    try:
        extra_headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Referer": referer,
            "Origin": referer.rsplit("/", 1)[0] if referer else "https://embedplayer2.xyz",
            "Accept": "*/*",
            "Accept-Language": "pt-BR,pt;q=0.9",
            "Sec-Fetch-Dest": "empty",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Site": "cross-site",
        }

        r = http_get(url, extra_headers, timeout=15)
        content_type = r.headers.get("Content-Type", "application/octet-stream")
        is_m3u8 = "#EXTM3U" in r.text[:300] or ".m3u8" in url

        if is_m3u8:
            host = request.host_url.rstrip("/")
            if "onrender.com" in host and host.startswith("http://"):
                host = host.replace("http://", "https://")

            parsed = urllib.parse.urlparse(url)
            base_dir = url.rsplit("/", 1)[0] if "/" in url else url

            def resolver(rel):
                if rel.startswith(("http://", "https://")):
                    return rel
                if rel.startswith("//"):
                    return f"{parsed.scheme}:{rel}"
                if rel.startswith("/"):
                    return f"{parsed.scheme}://{parsed.netloc}{rel}"
                return f"{base_dir}/{rel}"

            def proxify(u):
                enc = urllib.parse.quote(u, safe='')
                ref = urllib.parse.quote(referer, safe='')
                return f"{host}/api/proxy/vip?url={enc}&referer={ref}"

            linhas = []
            for linha in r.text.splitlines():
                linha_stripped = linha.strip()
                if not linha_stripped:
                    linhas.append(linha)
                    continue
                if 'URI="' in linha_stripped:
                    def repl_uri(m):
                        return f'URI="{proxify(resolver(m.group(1)))}"'
                    linhas.append(re.sub(r'URI="([^"]+)"', repl_uri, linha))
                    continue
                if linha_stripped.startswith("#"):
                    linhas.append(linha)
                    continue
                linhas.append(proxify(resolver(linha_stripped)))

            return Response(
                "\n".join(linhas),
                content_type="application/vnd.apple.mpegurl"
            )

        return Response(r.content, content_type=content_type)

    except Exception as e:
        return jsonify({"erro_proxy_vip": str(e), "url_tentada": url}), 500

@app.route("/api/teste-bloqueio")
def teste_bloqueio():
    try:
        headers_page = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            'Referer': 'https://v2.watchplay.shop/'
        }
        r_page = requests.get('https://v2.watchplay.shop/movie/550', headers=headers_page, timeout=10)
        m = re.search(r'url:\s*["\']([^"\']+)["\']', r_page.text)
        
        if not m:
            return jsonify({"erro": "Não achou o M3U8 no HTML"}), 500
            
        m3u8_url = m.group(1).replace('\\/', '/')
        
        headers_video = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            'Referer': 'https://v2.watchplay.shop/',
            'Origin': 'https://v2.watchplay.shop'
        }
        
        r_video = requests.get(m3u8_url, headers=headers_video, timeout=10)
        
        return jsonify({
            "link_extraido": m3u8_url,
            "status_do_video": r_video.status_code,
            "motivo": "Se status 403, o Vercel está bloqueado pelo Cloudflare. Se status 200, o link está acessível.",
            "preview_resposta": r_video.text[:200] if r_video.status_code != 200 else "OK"
        })
        
    except Exception as e:
        return jsonify({"erro": str(e)}), 500

@app.route("/api/debug/fetch")
def debug_fetch():
    url = request.args.get("url")
    if not url:
        return jsonify({"erro": "Faltando ?url="}), 400

    try:
        r = requests.get(url, headers={
            "User-Agent": USER_AGENT,
            "Accept": "*/*",
            "Referer": "https://playerflix.ink/",
        }, timeout=15)
        return Response(r.text, content_type="text/plain; charset=utf-8")
    except Exception as e:
        return jsonify({"erro": str(e)}), 500

@app.route("/api/debug/post", methods=["POST"])
def debug_post():
    url = request.args.get("url")
    referer = request.args.get("referer", "")
    if not url:
        return jsonify({"erro": "Faltando ?url="}), 400

    try:
        body = request.get_json(silent=True) or {}
        data_str = body.get("data", "")

        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "Content-Type": "application/x-www-form-urlencoded",
            "X-Requested-With": "XMLHttpRequest",
            "Origin": "https://embedplayer2.xyz",
        }
        if referer:
            headers["Referer"] = referer

        r = requests.post(url, headers=headers, data=data_str, timeout=15)
        return Response(r.text, content_type="text/plain; charset=utf-8")
    except Exception as e:
        return jsonify({"erro": str(e)}), 500

if __name__ == "__main__":
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:
        pass

    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)