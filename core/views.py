from django.shortcuts import render, redirect
from django.http import JsonResponse, HttpResponse, HttpResponseForbidden
from django.views.decorators.csrf import csrf_exempt
from django.utils import timezone
from django.contrib.auth.decorators import login_required, user_passes_test
from django.contrib.auth.hashers import make_password
from django.contrib.auth import update_session_auth_hash
from django.db import transaction, connection
from django.db.models import Case, When, Value, IntegerField, Count, Q
from django.apps import apps
from django.core import serializers
from django.core.management.color import no_style
from functools import wraps
from urllib.parse import urlparse, parse_qs, urlencode
import os
import re
import json
from datetime import datetime, time, timedelta

from .models import Empresa, Fila, Senha, Usuario, ConfiguracaoPainel

# --- 1. REGRAS DE PERMISSÃO ---

def checar_senha_obrigatoria(view_func):
    @wraps(view_func)
    def _wrapped_view(request, *args, **kwargs):
        if request.user.is_authenticated and getattr(request.user, 'precisa_alterar_senha', False):
            return redirect('alterar_senha')
        return view_func(request, *args, **kwargs)
    return _wrapped_view

def pode_acessar_recepcao(user):
    if not user.is_authenticated: return False
    return user.perfil in ['RECEPCIONISTA', 'ADMINISTRATIVO', 'FULL'] or user.is_superuser

def pode_acessar_consultorio(user):
    if not user.is_authenticated: return False
    return user.perfil in ['CONSULTORIO', 'ADMINISTRATIVO', 'FULL'] or user.is_superuser

def pode_ver_relatorios(user):
    if not user.is_authenticated: return False
    return user.perfil in ['ADMINISTRATIVO', 'FULL'] or user.is_superuser

def is_gestor(user):
    if not user.is_authenticated: return False
    return user.perfil == 'FULL' or user.is_superuser

def somente_gestor_ti(api=False):
    """Restringe acesso exclusivamente ao perfil Gestor TI (FULL ou superuser), retornando 403 para outros perfis."""
    def decorator(view_func):
        @wraps(view_func)
        def _wrapped_view(request, *args, **kwargs):
            if not request.user.is_authenticated:
                if api:
                    return JsonResponse({'sucesso': False, 'erro': 'Autenticação necessária.'}, status=401)
                return redirect(f"/login/?next={request.path}")
            if getattr(request.user, 'precisa_alterar_senha', False):
                if api:
                    return JsonResponse({'sucesso': False, 'erro': 'É necessário alterar sua senha antes de prosseguir.'}, status=403)
                return redirect('alterar_senha')
            if not is_gestor(request.user):
                if api:
                    return JsonResponse({
                        'sucesso': False,
                        'erro': 'Acesso negado (403). Esta funcionalidade é exclusiva do perfil Gestor TI.'
                    }, status=403)
                html_403 = """
                <!DOCTYPE html>
                <html lang="pt-br">
                <head>
                    <meta charset="UTF-8">
                    <meta name="viewport" content="width=device-width, initial-scale=1.0">
                    <title>Acesso Negado (403)</title>
                    <link href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.0/dist/css/bootstrap.min.css" rel="stylesheet">
                </head>
                <body class="bg-light d-flex align-items-center justify-content-center" style="min-height: 100vh;">
                    <div class="card shadow-sm border-0 p-4 text-center" style="max-width: 460px; width: 100%;">
                        <h1 class="display-5 fw-bold text-danger mb-2">403</h1>
                        <h5 class="fw-bold mb-3">Acesso Negado</h5>
                        <p class="text-muted mb-4">Esta área é restrita exclusivamente a usuários com o perfil <strong>Gestor TI</strong>.</p>
                        <a href="/" class="btn btn-primary w-100">Voltar ao Início</a>
                    </div>
                </body>
                </html>
                """
                return HttpResponseForbidden(html_403)
            return view_func(request, *args, **kwargs)
        return _wrapped_view
    return decorator


# --- HELPERS DE CONFIGURAÇÃO DO PAINEL (YOUTUBE / MÍDIA) ---

def converter_youtube_para_embed(url_bruta, mutado=True, loop=True):
    """Converte links comuns do YouTube (watch, youtu.be, shorts, live, embed, playlist) em URL embed."""
    if not url_bruta or not str(url_bruta).strip():
        return '', 'Informe um link válido do YouTube.'

    url = str(url_bruta).strip()
    if not re.match(r'^https?://', url, re.IGNORECASE):
        url = 'https://' + url

    parsed = urlparse(url)
    host = (parsed.netloc or '').lower()
    if host.startswith('www.'):
        host = host[4:]

    hosts_validos = {'youtube.com', 'm.youtube.com', 'music.youtube.com', 'youtu.be', 'youtube-nocookie.com'}
    if host not in hosts_validos:
        return '', 'O link informado não pertence ao YouTube.'

    query = parse_qs(parsed.query)
    partes_caminho = [p for p in parsed.path.split('/') if p]

    video_id = None
    playlist_id = query.get('list', [None])[0]

    if host == 'youtu.be':
        if partes_caminho:
            video_id = partes_caminho[0]
    else:
        if partes_caminho:
            primeiro = partes_caminho[0]
            if primeiro == 'watch':
                video_id = query.get('v', [None])[0]
            elif primeiro in ('embed', 'shorts', 'live', 'v') and len(partes_caminho) >= 2:
                if partes_caminho[1] != 'videoseries':
                    video_id = partes_caminho[1]
            elif primeiro == 'playlist':
                playlist_id = query.get('list', [None])[0]
        elif 'v' in query:
            video_id = query.get('v', [None])[0]

    if video_id and not re.match(r'^[A-Za-z0-9_-]{11}$', video_id):
        video_id = None
    if playlist_id and not re.match(r'^[A-Za-z0-9_-]{10,}$', playlist_id):
        playlist_id = None

    if not video_id and not playlist_id:
        return '', 'Não foi possível identificar o vídeo ou playlist nesse link do YouTube.'

    params = {
        'autoplay': '1',
        'mute': '1' if mutado else '0',
        'rel': '0',
        'modestbranding': '1',
        'playsinline': '1',
    }

    if playlist_id:
        params['list'] = playlist_id
        if loop:
            params['loop'] = '1'
        base = f"https://www.youtube.com/embed/{video_id}" if video_id else "https://www.youtube.com/embed/videoseries"
    else:
        if loop:
            params['loop'] = '1'
            params['playlist'] = video_id
        base = f"https://www.youtube.com/embed/{video_id}"

    return f"{base}?{urlencode(params)}", None


def _serializar_config_painel(config, empresa_id=None):
    """Serializa a ConfiguracaoPainel com defaults seguros caso ainda não exista registro."""
    if not config:
        return {
            'empresa_id': int(empresa_id) if empresa_id else None,
            'modo_exibicao': 'TELA_CHEIA',
            'origem_video': 'YOUTUBE',
            'youtube_url': '',
            'youtube_embed_url': '',
            'video_url': '',
            'video_nome': '',
            'video_mutado': True,
            'video_loop': True,
            'atualizado_em': '',
            'versao_config': 'TELA_CHEIA|PADRAO',
        }

    youtube_embed = ''
    if config.origem_video == 'YOUTUBE' and config.youtube_url:
        youtube_embed, _ = converter_youtube_para_embed(
            config.youtube_url,
            mutado=config.video_mutado,
            loop=config.video_loop,
        )

    video_url = ''
    video_nome = ''
    if config.video_arquivo and config.video_arquivo.name:
        try:
            video_url = config.video_arquivo.url
            video_nome = os.path.basename(config.video_arquivo.name)
        except Exception:
            video_url = ''
            video_nome = ''

    versao_config = "|".join([
        str(config.modo_exibicao),
        str(config.origem_video),
        str(youtube_embed),
        str(video_url),
        '1' if config.video_mutado else '0',
        '1' if config.video_loop else '0',
    ])

    return {
        'empresa_id': config.empresa_id,
        'modo_exibicao': config.modo_exibicao,
        'origem_video': config.origem_video,
        'youtube_url': config.youtube_url or '',
        'youtube_embed_url': youtube_embed,
        'video_url': video_url,
        'video_nome': video_nome,
        'video_mutado': bool(config.video_mutado),
        'video_loop': bool(config.video_loop),
        'atualizado_em': timezone.localtime(config.atualizado_em).strftime('%d/%m/%Y %H:%M') if config.atualizado_em else '',
        'versao_config': versao_config,
    }


# --- 2. ÁREA PÚBLICA (TOTEM E PAINEL) ---

def totem(request):
    empresas = Empresa.objects.filter(ativo=True)
    filas = Fila.objects.filter(ativo=True)
    filas_list = list(filas.values('id', 'empresa_id', 'nome', 'emite_normal', 'emite_preferencial', 'emite_preferencial_80'))
    return render(request, 'totem.html', {'empresas': empresas, 'filas_json': json.dumps(filas_list)})

@csrf_exempt
def gerar_senha(request):
    if request.method == 'POST':
        try:
            dados = json.loads(request.body)
            fila = Fila.objects.get(id=dados.get('fila_id'))
            
            # --- CORREÇÃO DE FUSO HORÁRIO ---
            # Garante que a data considerada para a sequência é a data LOCAL (Brasil) e não UTC
            hoje = timezone.localtime(timezone.now()).date()
            
            ultima_senha = Senha.objects.filter(fila=fila, data_emissao__date=hoje).order_by('-numero_sequencial').first()
            proximo_numero = (ultima_senha.numero_sequencial + 1) if ultima_senha else fila.numero_inicial
            codigo_impresso = f"{fila.prefixo}{proximo_numero:04d}"
            
            nova_senha = Senha.objects.create(fila=fila, numero_sequencial=proximo_numero, codigo_impresso=codigo_impresso, prioridade=dados.get('prioridade'), status='EMITIDA')
            
            return JsonResponse({'sucesso': True, 'senha': codigo_impresso, 'fila': fila.nome, 'empresa': fila.empresa.nome, 'prioridade_texto': nova_senha.get_prioridade_display(), 'data_hora': timezone.localtime(nova_senha.data_emissao).strftime('%d/%m/%Y %H:%M')})
        except Exception as e: return JsonResponse({'sucesso': False, 'erro': str(e)})
    return JsonResponse({'sucesso': False})

def painel(request):
    empresas = Empresa.objects.filter(ativo=True)
    filas = Fila.objects.filter(ativo=True)
    filas_list = list(filas.values('id', 'empresa_id', 'nome'))
    return render(request, 'painel.html', {'empresas': empresas, 'filas_json': json.dumps(filas_list)})

def api_obter_config_painel(request):
    empresa_id = request.GET.get('empresa_id')
    if not empresa_id:
        return JsonResponse({'sucesso': True, 'config': _serializar_config_painel(None)})
    try:
        config = ConfiguracaoPainel.objects.filter(empresa_id=empresa_id).first()
        return JsonResponse({'sucesso': True, 'config': _serializar_config_painel(config, empresa_id=empresa_id)})
    except Exception as e:
        return JsonResponse({'sucesso': False, 'erro': str(e)}, status=400)

@csrf_exempt
def dados_painel(request):
    if request.method == 'POST':
        try:
            dados = json.loads(request.body)
            empresa_id = dados.get('empresa_id')
            filas_ids = dados.get('filas_ids', [])
            
            if not empresa_id: 
                return JsonResponse({'sucesso': True, 'atual': None, 'ultimas': [], 'config_painel': _serializar_config_painel(None)})
            
            # Filtro original
            filtros = {'fila__empresa_id': empresa_id, 'status__in': ['CHAMADA', 'CHAMADA_NOMINAL', 'FINALIZADA']}
            if filas_ids and len(filas_ids) > 0: 
                filtros['fila_id__in'] = filas_ids
            
            # Buscamos as últimas 6 senhas ordenadas pela hora da chamada
            senhas_qs = Senha.objects.filter(**filtros).exclude(data_chamada__isnull=True).order_by('-data_chamada')[:6]
            
            # --- LÓGICA DE CORREÇÃO ---
            atual = None
            lista_para_historico = []

            # Verifica se existe alguma senha
            if senhas_qs.exists():
                primeira_senha = senhas_qs[0]

                # SÓ define como 'atual' (Grande) se estiver sendo chamada AGORA.
                # Se já foi FINALIZADA, ela não deve aparecer em destaque, apenas no histórico.
                if primeira_senha.status in ['CHAMADA', 'CHAMADA_NOMINAL']:
                    atual = {
                        'id': primeira_senha.id,
                        'codigo': primeira_senha.nome_paciente if primeira_senha.status == 'CHAMADA_NOMINAL' and primeira_senha.nome_paciente else primeira_senha.codigo_impresso,
                        'tipo_chamada': 'NOME' if primeira_senha.status == 'CHAMADA_NOMINAL' else 'SENHA',
                        'fila_nome': primeira_senha.fila.nome,
                        'guiche': getattr(primeira_senha, 'local_chamada', 'SALA 1') or 'SALA 1',
                        'hora_chamada': primeira_senha.data_chamada.timestamp() if primeira_senha.data_chamada else 0
                    }
                    # O histórico são as próximas (exclui a primeira)
                    lista_para_historico = senhas_qs[1:]
                else:
                    # Se a primeira já está FINALIZADA, então não tem ninguém sendo chamado agora.
                    # A tela "Atual" fica vazia, e todas vão para o histórico.
                    atual = None
                    lista_para_historico = senhas_qs

            # Monta a lista do histórico (lado direito da TV)
            ultimas = []
            for s in lista_para_historico:
                texto = s.nome_paciente if s.status == 'CHAMADA_NOMINAL' and s.nome_paciente else s.codigo_impresso
                ultimas.append({
                    'id': s.id,
                    'codigo': texto,
                    'tipo_chamada': 'NOME' if s.status == 'CHAMADA_NOMINAL' else 'SENHA',
                    'fila_nome': s.fila.nome,
                    'guiche': getattr(s, 'local_chamada', 'SALA 1') or 'SALA 1',
                    'hora_chamada': s.data_chamada.timestamp() if s.data_chamada else 0
                })

            # Configuração persistida do painel para esta empresa
            config_obj = ConfiguracaoPainel.objects.filter(empresa_id=empresa_id).first()
            config_painel = _serializar_config_painel(config_obj, empresa_id=empresa_id)

            return JsonResponse({
                'sucesso': True,
                'atual': atual,
                'ultimas': ultimas,
                'config_painel': config_painel,
            })
            
        except Exception as e: 
            return JsonResponse({'sucesso': False, 'erro': str(e)})
            
    return JsonResponse({'sucesso': False})


# --- 3. ÁREA DA RECEPÇÃO ---

@login_required(login_url='/login/')
@user_passes_test(pode_acessar_recepcao, login_url='/login/?error=acesso_negado')
@checar_senha_obrigatoria
def chamada_senhas(request):
    if getattr(request.user, 'empresa', None) is None: return render(request, 'chamada.html', {'erro': 'Usuário sem empresa.'})
    filas = Fila.objects.filter(empresa=request.user.empresa, ativo=True)
    return render(request, 'chamada.html', {'filas': filas, 'empresa_nome': request.user.empresa.nome})

@login_required(login_url='/login/')
def listar_senhas(request): 
    if not getattr(request.user, 'empresa', None): return JsonResponse({'sucesso': False})
    
    # --- CORREÇÃO DE FUSO HORÁRIO ---
    # Pega a data local (Brasil) para filtrar apenas o dia de hoje corretamente
    hoje = timezone.localtime(timezone.now()).date()
    
    senhas = Senha.objects.filter(
        fila__empresa=request.user.empresa, 
        status__in=['EMITIDA', 'CHAMADA', 'AGUARDANDO', 'CHAMADA_NOMINAL', 'ATENDIDA', 'FINALIZADA', 'NAO_COMPARECEU'], 
        data_emissao__date=hoje
    ).annotate(
        ordem=Case(When(prioridade='P80', then=Value(1)), When(prioridade='P', then=Value(2)), When(prioridade='N', then=Value(3)), output_field=IntegerField())
    ).order_by('ordem', 'data_emissao')

    lista = [{'id': s.id, 'codigo': s.codigo_impresso, 'nome_paciente': s.nome_paciente, 'fila_id': s.fila.id, 'fila_nome': s.fila.nome, 'prioridade': s.get_prioridade_display(), 'status': s.status, 'hora': timezone.localtime(s.data_emissao).strftime('%H:%M:%S')} for s in senhas]
    return JsonResponse({'sucesso': True, 'senhas': lista})


# --- 4. ÁREA DO CONSULTÓRIO ---

@login_required(login_url='/login/')
@user_passes_test(pode_acessar_consultorio, login_url='/chamada/')
@checar_senha_obrigatoria
def area_medico(request):
    if getattr(request.user, 'empresa', None) is None: return render(request, 'area_medico.html', {'erro': 'Usuário sem empresa.'})
    filas = Fila.objects.filter(empresa=request.user.empresa, ativo=True)
    return render(request, 'area_medico.html', {'filas': filas})

@login_required(login_url='/login/')
def listar_pacientes_medico(request): 
    if not getattr(request.user, 'empresa', None): return JsonResponse({'sucesso': False})
    
    # --- CORREÇÃO DE FUSO HORÁRIO ---
    hoje = timezone.localtime(timezone.now()).date()
    
    senhas = Senha.objects.filter(
        fila__empresa=request.user.empresa, 
        status__in=['AGUARDANDO', 'CHAMADA_NOMINAL', 'FINALIZADA', 'NAO_COMPARECEU'], 
        data_emissao__date=hoje
    ).order_by('data_encaminhamento')

    lista = [{'id': s.id, 'codigo': s.codigo_impresso, 'nome': s.nome_paciente, 'fila_id': s.fila.id, 'fila_nome': s.fila.nome, 'prioridade': s.get_prioridade_display(), 'status': s.status, 'hora_chegada': timezone.localtime(s.data_encaminhamento).strftime('%H:%M') if s.data_encaminhamento else '--:--'} for s in senhas]
    return JsonResponse({'sucesso': True, 'pacientes': lista})


# --- 5. AÇÕES DE ATENDIMENTO ---

@csrf_exempt
@login_required(login_url='/login/')
def atualizar_senha(request):
    if request.method == 'POST':
        try:
            dados = json.loads(request.body)
            senha = Senha.objects.get(id=dados.get('senha_id'), fila__empresa=request.user.empresa)
            acao = dados.get('acao')
            agora = timezone.now()

            if acao == 'CHAMAR': 
                senha.status, senha.data_chamada, senha.local_chamada = 'CHAMADA', agora, dados.get('local_chamada', 'RECEPÇÃO')
            elif acao == 'ENCAMINHAR':
                senha.status, senha.nome_paciente, senha.usuario_recepcao, senha.data_encaminhamento = 'AGUARDANDO', dados.get('nome_paciente'), request.user, agora
            elif acao == 'ATENDER': 
                senha.status, senha.nome_paciente, senha.usuario_atendimento, senha.data_conclusao = 'ATENDIDA', dados.get('nome_paciente'), request.user, agora
            elif acao == 'CHAMAR_NOMINAL': 
                senha.status, senha.data_chamada, senha.local_chamada = 'CHAMADA_NOMINAL', agora, dados.get('local_chamada', 'CONSULTÓRIO')
            elif acao == 'FINALIZAR': 
                senha.status, senha.usuario_atendimento, senha.data_conclusao = 'FINALIZADA', request.user, agora
                if not senha.data_chamada or (senha.data_encaminhamento and senha.data_chamada < senha.data_encaminhamento): senha.data_chamada, senha.local_chamada = agora, dados.get('local_chamada', 'CONSULTÓRIO')
            elif acao == 'NAO_COMPARECEU': 
                senha.status, senha.usuario_atendimento, senha.data_conclusao = 'NAO_COMPARECEU', request.user, agora
                if not senha.data_chamada or (senha.data_encaminhamento and senha.data_chamada < senha.data_encaminhamento): senha.data_chamada, senha.local_chamada = agora, dados.get('local_chamada', 'CONSULTÓRIO')
            elif acao == 'EXCLUIR':
                senha.status, senha.justificativa_exclusao, senha.usuario_exclusao, senha.data_conclusao = 'EXCLUIDA', dados.get('justificativa'), request.user, agora

            senha.save()
            return JsonResponse({'sucesso': True})
        except Exception as e: return JsonResponse({'sucesso': False, 'erro': str(e)})
    return JsonResponse({'sucesso': False})


# --- 6. RELATÓRIOS ---

@login_required(login_url='/login/')
@checar_senha_obrigatoria
@user_passes_test(pode_ver_relatorios, login_url='/chamada/')
def relatorios(request):
    return render(request, 'relatorios.html')

@csrf_exempt
@login_required(login_url='/login/')
@user_passes_test(pode_ver_relatorios, login_url='/chamada/')
def api_gerar_relatorio(request):
    if request.method == 'POST':
        try:
            dados = json.loads(request.body)
            inicio_str, fim_str, tipo = dados.get('data_inicio'), dados.get('data_fim'), dados.get('tipo')
            if not inicio_str or not fim_str: return JsonResponse({'sucesso': False, 'erro': 'Datas obrigatórias.'})

            inicio = timezone.make_aware(datetime.combine(datetime.strptime(inicio_str, '%Y-%m-%d').date(), time.min))
            fim = timezone.make_aware(datetime.combine(datetime.strptime(fim_str, '%Y-%m-%d').date(), time.max))
            senhas = Senha.objects.filter(fila__empresa=request.user.empresa, data_emissao__gte=inicio, data_emissao__lte=fim).order_by('data_emissao')
            
            res, nome_rel, colunas = [], "", []
            def fmt_delta(d): return f"{int(d.total_seconds())//3600:02d}:{(int(d.total_seconds())%3600)//60:02d}:{int(d.total_seconds())%60:02d}" if d else "--"

            if tipo == 'FILA':
                nome_rel = 'Resumo por Fila'
                for f in Fila.objects.filter(empresa=request.user.empresa):
                    q = senhas.filter(fila=f)
                    total = q.count()
                    if total > 0: res.append({'Fila': f.nome, 'Emitidas': total, 'Atendidas': q.filter(Q(status='ATENDIDA')|Q(status='FINALIZADA')).count(), 'Canceladas': q.filter(Q(status='EXCLUIDA')|Q(status='NAO_COMPARECEU')).count()})
            elif tipo == 'USUARIO':
                nome_rel = 'Produtividade'
                for u in senhas.filter(status__in=['ATENDIDA','FINALIZADA','NAO_COMPARECEU']).values('usuario_atendimento__first_name','usuario_atendimento__username').annotate(total=Count('id')).order_by('-total'):
                    res.append({'Atendente': u['usuario_atendimento__first_name'] or u['usuario_atendimento__username'], 'Senhas': u['total']})
            elif tipo == 'DETALHADO':
                nome_rel = "Detalhamento Completo"
                colunas = ['Paciente', 'Senha', 'Retirada', 'Encaminhamento', 'Espera Recep.', 'Chamada Méd.', 'Espera Méd.', 'Finalização', 'Duração', 'Situação']
                for s in senhas:
                    e, enc, cham, fin = s.data_emissao, s.data_encaminhamento or s.data_conclusao, None, s.data_conclusao
                    if s.data_encaminhamento and s.data_chamada and s.data_chamada >= s.data_encaminhamento: cham = s.data_chamada
                    d_rec = (enc - e) if enc and e else None
                    d_esp_med = (cham - enc) if cham and enc else None
                    d_dur = (fin - cham) if cham and fin else None
                    
                    sit = "Aberto"
                    if s.status == 'ATENDIDA': sit = "Finalizado Recepção"
                    elif s.status == 'FINALIZADA': sit = "Finalizado Consultório"
                    elif s.status == 'NAO_COMPARECEU': sit = "Não Compareceu"
                    elif s.status == 'EXCLUIDA': sit = "Excluída"
                    elif s.status == 'AGUARDANDO': sit = "Aguardando Médico"
                    elif s.status == 'CHAMADA_NOMINAL': sit = "Em Atendimento"

                    res.append({
                        'Paciente': s.nome_paciente or '--', 'Senha': s.codigo_impresso, 'Retirada': timezone.localtime(e).strftime('%d/%m %H:%M'),
                        'Encaminhamento': timezone.localtime(enc).strftime('%d/%m %H:%M') if enc else '--', 'Espera Recep.': fmt_delta(d_rec),
                        'Chamada Méd.': timezone.localtime(cham).strftime('%d/%m %H:%M') if cham else '--', 'Espera Méd.': fmt_delta(d_esp_med),
                        'Finalização': timezone.localtime(fin).strftime('%d/%m %H:%M') if fin else '--', 'Duração': fmt_delta(d_dur), 'Situação': sit
                    })
            
            return JsonResponse({'sucesso': True, 'dados': res, 'empresa': request.user.empresa.nome, 'nome_relatorio': nome_rel, 'colunas': colunas or (list(res[0].keys()) if res else [])})
        except Exception as e: return JsonResponse({'sucesso': False, 'erro': str(e)})
    return JsonResponse({'sucesso': False})


# --- 7. GESTÃO / BACKOFFICE (Perfil: FULL) ---

@login_required(login_url='/login/')
@user_passes_test(is_gestor, login_url='/chamada/')
@checar_senha_obrigatoria
def gestao_filas(request):
    return render(request, 'gestao_filas.html', {'empresas': Empresa.objects.all(), 'filas': Fila.objects.all().order_by('empresa__nome', 'nome')})

@csrf_exempt
@login_required(login_url='/login/')
@user_passes_test(is_gestor, login_url='/chamada/')
def api_salvar_fila(request):
    if request.method == 'POST':
        try:
            d = json.loads(request.body)
            f = Fila.objects.get(id=d.get('id')) if d.get('id') else Fila()
            f.empresa_id, f.nome, f.prefixo, f.numero_inicial, f.emite_normal, f.emite_preferencial, f.emite_preferencial_80, f.ativo = d.get('empresa_id'), d.get('nome'), d.get('prefixo'), int(d.get('numero_inicial', 1)), d.get('emite_normal'), d.get('emite_preferencial'), d.get('emite_preferencial_80'), d.get('ativo')
            f.save()
            return JsonResponse({'sucesso': True})
        except Exception as e: return JsonResponse({'sucesso': False, 'erro': str(e)})
    return JsonResponse({'sucesso': False})

@csrf_exempt
@login_required(login_url='/login/')
@user_passes_test(is_gestor, login_url='/chamada/')
def api_excluir_fila(request):
    if request.method == 'POST':
        try: Fila.objects.get(id=json.loads(request.body).get('id')).delete(); return JsonResponse({'sucesso': True})
        except Exception as e: return JsonResponse({'sucesso': False, 'erro': str(e)})
    return JsonResponse({'sucesso': False})

@login_required(login_url='/login/')
@user_passes_test(is_gestor, login_url='/chamada/')
@checar_senha_obrigatoria
def gestao_empresas(request):
    return render(request, 'gestao_empresas.html', {'empresas': Empresa.objects.all().order_by('nome')})

@csrf_exempt
@login_required(login_url='/login/')
@user_passes_test(is_gestor, login_url='/chamada/')
def api_salvar_empresa(request):
    if request.method == 'POST':
        try:
            d = json.loads(request.body)
            e = Empresa.objects.get(id=d.get('id')) if d.get('id') else Empresa()
            e.nome, e.ativo = d.get('nome').upper(), d.get('ativo')
            e.save()
            return JsonResponse({'sucesso': True})
        except Exception as e: return JsonResponse({'sucesso': False, 'erro': str(e)})
    return JsonResponse({'sucesso': False})

@csrf_exempt
@login_required(login_url='/login/')
@user_passes_test(is_gestor, login_url='/chamada/')
def api_excluir_empresa(request):
    if request.method == 'POST':
        try: Empresa.objects.get(id=json.loads(request.body).get('id')).delete(); return JsonResponse({'sucesso': True})
        except Exception as e: return JsonResponse({'sucesso': False, 'erro': str(e)})
    return JsonResponse({'sucesso': False})

@login_required(login_url='/login/')
@user_passes_test(is_gestor, login_url='/chamada/')
@checar_senha_obrigatoria
def gestao_usuarios(request):
    return render(request, 'gestao_usuarios.html', {'usuarios': Usuario.objects.all().order_by('first_name'), 'empresas': Empresa.objects.filter(ativo=True)})

@csrf_exempt
@login_required(login_url='/login/')
@user_passes_test(is_gestor, login_url='/chamada/')
def api_salvar_usuario(request):
    if request.method == 'POST':
        try:
            d = json.loads(request.body)
            uid = d.get('id')
            if not uid and Usuario.objects.filter(username=d.get('username')).exists(): return JsonResponse({'sucesso': False, 'erro': 'Login em uso.'})
            u = Usuario.objects.get(id=uid) if uid else Usuario()
            if not uid: u.set_password('mudar@123'); u.precisa_alterar_senha = True
            
            u.username, u.first_name, u.last_name, u.cpf, u.perfil, u.is_active = d.get('username'), d.get('first_name'), d.get('last_name'), d.get('cpf'), d.get('perfil'), d.get('is_active')
            u.is_staff = u.is_superuser = (u.perfil == 'FULL') # Apenas FULL vira superuser
            u.empresa_id = d.get('empresa_id')
            u.data_nascimento = d.get('data_nascimento') or None
            
            u.save()
            return JsonResponse({'sucesso': True})
        except Exception as e: return JsonResponse({'sucesso': False, 'erro': str(e)})
    return JsonResponse({'sucesso': False})

@csrf_exempt
@login_required(login_url='/login/')
@user_passes_test(is_gestor, login_url='/chamada/')
def api_excluir_usuario(request):
    if request.method == 'POST':
        try:
            uid = json.loads(request.body).get('id')
            if request.user.id == int(uid): return JsonResponse({'sucesso': False, 'erro': 'Não exclua a si mesmo.'})
            Usuario.objects.get(id=uid).delete()
            return JsonResponse({'sucesso': True})
        except Exception as e: return JsonResponse({'sucesso': False, 'erro': str(e)})
    return JsonResponse({'sucesso': False})

@csrf_exempt
@login_required(login_url='/login/')
@user_passes_test(is_gestor, login_url='/chamada/')
def api_resetar_senha(request):
    if request.method == 'POST':
        try:
            u = Usuario.objects.get(id=json.loads(request.body).get('id'))
            u.set_password('mudar@123'); u.precisa_alterar_senha = True; u.save()
            return JsonResponse({'sucesso': True})
        except Exception as e: return JsonResponse({'sucesso': False, 'erro': str(e)})
    return JsonResponse({'sucesso': False})

# --- 8. CONTA ---
@login_required(login_url='/login/')
def alterar_senha(request):
    erro = None
    if request.method == 'POST':
        s, c = request.POST.get('nova_senha'), request.POST.get('confirma_senha')
        if s != c: erro = 'Senhas não conferem.'
        elif len(s) < 8: erro = 'Senha muito curta.'
        else:
            request.user.set_password(s); request.user.precisa_alterar_senha = False; request.user.save()
            update_session_auth_hash(request, request.user)
            return redirect('chamada_senhas')
    return render(request, 'alterar_senha.html', {'erro': erro})

@login_required(login_url='/login/')
def inicio(request):
    if request.user.perfil == 'CONSULTORIO':
        return redirect('area_medico')
    return redirect('chamada_senhas')


# --- 9. BACKUP E RESTAURAÇÃO DA BASE DE DADOS (Exclusivo Gestor TI) ---

def _obter_modelos_ordenados_core():
    """Retorna os modelos do app 'core' em ordem topológica (dependências primeiro)."""
    modelos = list(apps.get_app_config('core').get_models())
    mapa_modelos = {m._meta.label_lower: m for m in modelos}
    dependencias = {m._meta.label_lower: set() for m in modelos}

    for modelo in modelos:
        chave = modelo._meta.label_lower
        for field in modelo._meta.get_fields():
            if (getattr(field, 'many_to_one', False) or getattr(field, 'one_to_one', False)) and not getattr(field, 'auto_created', False):
                rel_model = getattr(field, 'related_model', None)
                if rel_model is not None:
                    rel_label = rel_model._meta.label_lower
                    if rel_label in mapa_modelos and rel_label != chave:
                        dependencias[chave].add(rel_label)

    ordenados = []
    visitados = set()

    def visitar(label):
        if label in visitados:
            return
        visitados.add(label)
        for dep in sorted(dependencias[label]):
            visitar(dep)
        ordenados.append(mapa_modelos[label])

    for label in sorted(mapa_modelos.keys()):
        visitar(label)

    return ordenados


@somente_gestor_ti(api=False)
def gestao_backup(request):
    estatisticas = {
        'empresas': Empresa.objects.count(),
        'filas': Fila.objects.count(),
        'usuarios': Usuario.objects.count(),
        'senhas': Senha.objects.count(),
    }
    return render(request, 'gestao_backup.html', {'estatisticas': estatisticas})


@somente_gestor_ti(api=True)
def api_exportar_backup(request):
    if request.method != 'GET':
        return JsonResponse({'sucesso': False, 'erro': 'Método não permitido.'}, status=405)

    try:
        modelos_ordenados = _obter_modelos_ordenados_core()
        registros = []
        resumo = {}

        for modelo in modelos_ordenados:
            qs = modelo.objects.all().order_by('pk')
            label = modelo._meta.label_lower
            serializado = json.loads(
                serializers.serialize('json', qs, use_natural_foreign_keys=True)
            )
            resumo[label] = len(serializado)
            registros.extend(serializado)

        agora_local = timezone.localtime(timezone.now())
        payload = {
            'sistema': 'totem-senhas',
            'versao_backup': 1,
            'gerado_em': agora_local.isoformat(),
            'gerado_em_formatado': agora_local.strftime('%d/%m/%Y %H:%M:%S'),
            'gerado_por': request.user.username,
            'resumo': resumo,
            'total_registros': len(registros),
            'registros': registros,
        }

        nome_arquivo = f"backup_senhas_{agora_local.strftime('%Y-%m-%d_%H-%M-%S')}.json"
        conteudo = json.dumps(payload, ensure_ascii=False, indent=2)

        response = HttpResponse(conteudo, content_type='application/json; charset=utf-8')
        response['Content-Disposition'] = f'attachment; filename="{nome_arquivo}"'
        return response
    except Exception as e:
        return JsonResponse({'sucesso': False, 'erro': f'Falha ao gerar backup: {str(e)}'}, status=500)


@somente_gestor_ti(api=True)
def api_importar_backup(request):
    if request.method != 'POST':
        return JsonResponse({'sucesso': False, 'erro': 'Método não permitido.'}, status=405)

    arquivo = request.FILES.get('arquivo_backup')
    if not arquivo:
        return JsonResponse({'sucesso': False, 'erro': 'Nenhum arquivo de backup foi enviado.'}, status=400)

    if not arquivo.name.lower().endswith('.json'):
        return JsonResponse({'sucesso': False, 'erro': 'Formato inválido. Envie um arquivo com extensão .json gerado pelo sistema.'}, status=400)

    max_bytes = 50 * 1024 * 1024  # 50 MB
    if arquivo.size > max_bytes:
        return JsonResponse({'sucesso': False, 'erro': 'O arquivo excede o limite máximo permitido de 50 MB.'}, status=400)

    try:
        conteudo_str = arquivo.read().decode('utf-8-sig')
        dados = json.loads(conteudo_str)
    except UnicodeDecodeError:
        return JsonResponse({'sucesso': False, 'erro': 'Arquivo inválido. A codificação deve ser UTF-8.'}, status=400)
    except json.JSONDecodeError as e:
        return JsonResponse({'sucesso': False, 'erro': f'Arquivo JSON malformado: {str(e)}'}, status=400)

    # Validação estrutural do arquivo de backup
    if not isinstance(dados, dict) or dados.get('sistema') != 'totem-senhas' or 'registros' not in dados:
        return JsonResponse({
            'sucesso': False,
            'erro': 'Estrutura incompatível. Este arquivo não parece ser um backup válido gerado por este sistema.'
        }, status=400)

    registros = dados.get('registros')
    if not isinstance(registros, list) or len(registros) == 0:
        return JsonResponse({'sucesso': False, 'erro': 'O arquivo de backup não contém registros para restaurar.'}, status=400)

    modelos_ordenados = _obter_modelos_ordenados_core()
    ordem_labels = [m._meta.label_lower for m in modelos_ordenados]
    modelos_permitidos = set(ordem_labels)

    tem_gestor_ativo = False
    for idx, item in enumerate(registros):
        if not isinstance(item, dict) or 'model' not in item or 'pk' not in item or not isinstance(item.get('fields'), dict):
            return JsonResponse({'sucesso': False, 'erro': f'Registro #{idx + 1} com estrutura inválida no arquivo.'}, status=400)
        label_item = str(item['model']).lower()
        if label_item not in modelos_permitidos:
            return JsonResponse({
                'sucesso': False,
                'erro': f'O arquivo contém um modelo não reconhecido ou incompatível com esta versão: "{label_item}".'
            }, status=400)
        if label_item == 'core.usuario':
            campos_u = item['fields']
            if campos_u.get('is_active', True) and (campos_u.get('perfil') == 'FULL' or campos_u.get('is_superuser', False)):
                tem_gestor_ativo = True

    if not tem_gestor_ativo:
        return JsonResponse({
            'sucesso': False,
            'erro': 'Importação bloqueada por segurança: o backup precisa conter ao menos um usuário Gestor TI ativo.'
        }, status=400)

    # Ordena registros na ordem topológica das tabelas antes da deserialização
    registros_ordenados = sorted(
        registros,
        key=lambda r: (ordem_labels.index(str(r['model']).lower()), r.get('pk') or 0)
    )

    try:
        objetos_deserializados = list(
            serializers.deserialize('json', json.dumps(registros_ordenados))
        )
    except Exception as e:
        return JsonResponse({
            'sucesso': False,
            'erro': f'Erro ao validar os dados do backup antes da restauração: {str(e)}'
        }, status=400)

    # Execução protegida por transação atômica (rollback automático em qualquer erro)
    try:
        with transaction.atomic():
            for modelo in reversed(modelos_ordenados):
                modelo.objects.all().delete()

            resumo_restaurado = {}
            for obj_deserializado in objetos_deserializados:
                obj_deserializado.save()
                label = obj_deserializado.object._meta.label_lower
                resumo_restaurado[label] = resumo_restaurado.get(label, 0) + 1

            # Atualiza sequências de auto-incremento em bancos que exigem reset (ex: PostgreSQL)
            sql_sequencias = connection.ops.sequence_reset_sql(no_style(), modelos_ordenados)
            if sql_sequencias:
                with connection.cursor() as cursor:
                    for sql in sql_sequencias:
                        cursor.execute(sql)

        estatisticas_atuais = {
            'empresas': Empresa.objects.count(),
            'filas': Fila.objects.count(),
            'usuarios': Usuario.objects.count(),
            'senhas': Senha.objects.count(),
        }

        usuario_ainda_valido = Usuario.objects.filter(
            pk=request.user.pk,
            username=request.user.username,
            is_active=True
        ).exists()

        return JsonResponse({
            'sucesso': True,
            'mensagem': 'Base de dados restaurada com sucesso!',
            'total_registros': len(objetos_deserializados),
            'resumo': resumo_restaurado,
            'estatisticas': estatisticas_atuais,
            'precisa_relogin': not usuario_ainda_valido,
        })
    except Exception as e:
        return JsonResponse({
            'sucesso': False,
            'erro': f'Erro durante a restauração. Nenhuma alteração foi aplicada (rollback automático concluído). Detalhe: {str(e)}'
        }, status=500)


# --- 10. CONFIGURAÇÃO DO PAINEL / MODO TELA DIVIDIDA (Exclusivo Gestor TI) ---

@somente_gestor_ti(api=False)
def gestao_painel(request):
    empresas = Empresa.objects.all().order_by('nome')
    configs_map = {}
    for emp in empresas:
        cfg = ConfiguracaoPainel.objects.filter(empresa=emp).first()
        configs_map[str(emp.id)] = _serializar_config_painel(cfg, empresa_id=emp.id)

    empresa_padrao_id = ''
    if getattr(request.user, 'empresa_id', None):
        empresa_padrao_id = str(request.user.empresa_id)
    elif empresas.exists():
        empresa_padrao_id = str(empresas.first().id)

    return render(request, 'gestao_painel.html', {
        'empresas': empresas,
        'configs_json': json.dumps(configs_map),
        'empresa_padrao_id': empresa_padrao_id,
    })


@somente_gestor_ti(api=True)
def api_salvar_config_painel(request):
    if request.method != 'POST':
        return JsonResponse({'sucesso': False, 'erro': 'Método não permitido.'}, status=405)

    try:
        empresa_id = request.POST.get('empresa_id')
        if not empresa_id:
            return JsonResponse({'sucesso': False, 'erro': 'Selecione uma empresa/unidade.'}, status=400)

        try:
            empresa = Empresa.objects.get(id=empresa_id)
        except Empresa.DoesNotExist:
            return JsonResponse({'sucesso': False, 'erro': 'Empresa não encontrada.'}, status=404)

        modo_exibicao = request.POST.get('modo_exibicao', 'TELA_CHEIA')
        if modo_exibicao not in ('TELA_CHEIA', 'TELA_DIVIDIDA'):
            return JsonResponse({'sucesso': False, 'erro': 'Modo de exibição inválido.'}, status=400)

        origem_video = request.POST.get('origem_video', 'YOUTUBE')
        if origem_video not in ('YOUTUBE', 'LOCAL_SERVIDOR', 'LOCAL_MAQUINA'):
            return JsonResponse({'sucesso': False, 'erro': 'Origem de vídeo inválida.'}, status=400)

        youtube_url = (request.POST.get('youtube_url') or '').strip()
        video_mutado = str(request.POST.get('video_mutado', 'true')).lower() in ('true', '1', 'on', 'sim')
        video_loop = str(request.POST.get('video_loop', 'true')).lower() in ('true', '1', 'on', 'sim')
        remover_video = str(request.POST.get('remover_video', 'false')).lower() in ('true', '1', 'on', 'sim')
        arquivo_video = request.FILES.get('video_arquivo')

        config, _ = ConfiguracaoPainel.objects.get_or_create(empresa=empresa)

        # Validações específicas quando Tela Dividida estiver ativa
        if modo_exibicao == 'TELA_DIVIDIDA':
            if origem_video == 'YOUTUBE':
                embed_url, erro_yt = converter_youtube_para_embed(youtube_url, mutado=video_mutado, loop=video_loop)
                if erro_yt:
                    return JsonResponse({'sucesso': False, 'erro': erro_yt}, status=400)
            elif origem_video == 'LOCAL_SERVIDOR':
                possui_existente = bool(config.video_arquivo and config.video_arquivo.name) and not remover_video
                if not arquivo_video and not possui_existente:
                    return JsonResponse({
                        'sucesso': False,
                        'erro': 'Envie um arquivo de vídeo (.mp4, .webm, .ogg ou .mov) ou selecione outra origem.'
                    }, status=400)
        else:
            # Mesmo em tela cheia, se preencheu um link de YouTube, valida para evitar salvar URL quebrada
            if youtube_url:
                _, erro_yt = converter_youtube_para_embed(youtube_url, mutado=video_mutado, loop=video_loop)
                if erro_yt:
                    return JsonResponse({'sucesso': False, 'erro': erro_yt}, status=400)

        # Validação do arquivo de vídeo enviado (se houver)
        if arquivo_video:
            ext = os.path.splitext(arquivo_video.name)[1].lower()
            extensoes_permitidas = {'.mp4', '.webm', '.ogg', '.mov'}
            if ext not in extensoes_permitidas:
                return JsonResponse({
                    'sucesso': False,
                    'erro': 'Formato de vídeo não suportado. Envie arquivos .mp4, .webm, .ogg ou .mov.'
                }, status=400)
            max_video_bytes = 200 * 1024 * 1024  # 200 MB
            if arquivo_video.size > max_video_bytes:
                return JsonResponse({
                    'sucesso': False,
                    'erro': 'O arquivo de vídeo excede o limite de 200 MB. Para arquivos maiores, use a opção "Arquivo Local no Computador da TV".'
                }, status=400)

        # Aplica as alterações no modelo
        config.modo_exibicao = modo_exibicao
        config.origem_video = origem_video
        config.youtube_url = youtube_url or None
        config.video_mutado = video_mutado
        config.video_loop = video_loop

        if remover_video and not arquivo_video and config.video_arquivo:
            try:
                config.video_arquivo.delete(save=False)
            except Exception:
                pass
            config.video_arquivo = None

        if arquivo_video:
            arquivo_antigo = config.video_arquivo if config.video_arquivo and config.video_arquivo.name else None
            config.video_arquivo = arquivo_video
            config.save()
            if arquivo_antigo and arquivo_antigo.name != config.video_arquivo.name:
                try:
                    arquivo_antigo.delete(save=False)
                except Exception:
                    pass
        else:
            config.save()

        return JsonResponse({
            'sucesso': True,
            'mensagem': f'Configuração do painel da unidade "{empresa.nome}" salva com sucesso!',
            'config': _serializar_config_painel(config),
        })
    except Exception as e:
        return JsonResponse({'sucesso': False, 'erro': f'Erro ao salvar configuração: {str(e)}'}, status=500)