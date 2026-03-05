from django.shortcuts import render, redirect
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.utils import timezone
from django.contrib.auth.decorators import login_required, user_passes_test
from django.contrib.auth.hashers import make_password
from django.contrib.auth import update_session_auth_hash
from django.db.models import Case, When, Value, IntegerField, Count, Q
from functools import wraps
import re
import json
from datetime import datetime, time, timedelta

from .models import Empresa, Fila, Senha, Usuario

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

# No core/views.py

@csrf_exempt
def dados_painel(request):
    if request.method == 'POST':
        try:
            dados = json.loads(request.body)
            empresa_id = dados.get('empresa_id')
            filas_ids = dados.get('filas_ids', [])
            
            if not empresa_id: 
                return JsonResponse({'sucesso': True, 'atual': None, 'ultimas': []})
            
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

            return JsonResponse({'sucesso': True, 'atual': atual, 'ultimas': ultimas})
            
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