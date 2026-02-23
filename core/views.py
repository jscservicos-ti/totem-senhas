from django.shortcuts import render, redirect
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.utils import timezone
from django.contrib.auth.decorators import login_required, user_passes_test
from django.contrib.auth.hashers import make_password
from django.contrib.auth import update_session_auth_hash
from django.db.models import Case, When, Value, IntegerField, Count
from functools import wraps
import re
import json
from datetime import datetime, time

from .models import Empresa, Fila, Senha, Usuario

# --- DECORADORES DE SEGURANÇA ---

# 1. Expulsa o usuário para a tela de alterar senha se for o primeiro acesso
def checar_senha_obrigatoria(view_func):
    @wraps(view_func)
    def _wrapped_view(request, *args, **kwargs):
        if request.user.is_authenticated and getattr(request.user, 'precisa_alterar_senha', False):
            return redirect('alterar_senha')
        return view_func(request, *args, **kwargs)
    return _wrapped_view

# 2. Verifica se o usuário tem permissão FULL ou é Superuser
def is_gestor(user):
    return user.is_authenticated and (getattr(user, 'perfil', '') == 'FULL' or user.is_superuser)


# --- ÁREA DO TOTEM (Aberta) ---
def totem(request):
    empresas = Empresa.objects.filter(ativo=True)
    filas = Fila.objects.filter(ativo=True)
    filas_list = list(filas.values('id', 'empresa_id', 'nome', 'emite_normal', 'emite_preferencial', 'emite_preferencial_80'))
    
    return render(request, 'totem.html', {
        'empresas': empresas,
        'filas_json': json.dumps(filas_list)
    })

@csrf_exempt
def gerar_senha(request):
    if request.method == 'POST':
        try:
            dados = json.loads(request.body)
            fila = Fila.objects.get(id=dados.get('fila_id'))
            hoje = timezone.now().date()
            
            ultima_senha = Senha.objects.filter(fila=fila, data_emissao__date=hoje).order_by('-numero_sequencial').first()
            proximo_numero = (ultima_senha.numero_sequencial + 1) if ultima_senha else fila.numero_inicial
            codigo_impresso = f"{fila.prefixo}{proximo_numero:04d}"

            nova_senha = Senha.objects.create(
                fila=fila, numero_sequencial=proximo_numero, codigo_impresso=codigo_impresso,
                prioridade=dados.get('prioridade'), status='EMITIDA'
            )

            return JsonResponse({
                'sucesso': True, 'senha': codigo_impresso, 'fila': fila.nome,
                'empresa': fila.empresa.nome, 'prioridade_texto': nova_senha.get_prioridade_display(),
                'data_hora': timezone.localtime(nova_senha.data_emissao).strftime('%d/%m/%Y %H:%M')
            })
        except Exception as e:
            return JsonResponse({'sucesso': False, 'erro': str(e)})
    return JsonResponse({'sucesso': False})


# --- ÁREA DO PAINEL DA TV (Aberta) ---
def painel(request):
    empresas = Empresa.objects.filter(ativo=True)
    filas = Fila.objects.filter(ativo=True)
    filas_list = list(filas.values('id', 'empresa_id', 'nome'))
    
    return render(request, 'painel.html', {
        'empresas': empresas,
        'filas_json': json.dumps(filas_list)
    })

@csrf_exempt
def dados_painel(request):
    if request.method == 'POST':
        try:
            dados = json.loads(request.body)
            empresa_id = dados.get('empresa_id')
            filas_ids = dados.get('filas_ids', [])

            if not empresa_id or not filas_ids:
                return JsonResponse({'sucesso': True, 'atual': None, 'ultimas': []})

            senhas = Senha.objects.filter(
                fila__empresa_id=empresa_id,
                fila_id__in=filas_ids,
                status__in=['CHAMADA', 'ATENDIDA']
            ).exclude(data_chamada__isnull=True).order_by('-data_chamada')[:6]

            lista = [{
                'id': s.id,
                'codigo': s.codigo_impresso,
                'fila_nome': s.fila.nome,
                'guiche': getattr(s, 'local_chamada', 'SALA 1') or 'SALA 1',
                'hora_chamada': s.data_chamada.timestamp() if s.data_chamada else 0
            } for s in senhas]

            atual = lista[0] if len(lista) > 0 else None
            ultimas = lista[1:] if len(lista) > 1 else []

            return JsonResponse({'sucesso': True, 'atual': atual, 'ultimas': ultimas})
        except Exception as e:
            return JsonResponse({'sucesso': False, 'erro': str(e)})
    return JsonResponse({'sucesso': False})


# --- ÁREA DE ATENDIMENTO E RELATÓRIOS (Usuários Comuns e Full) ---
@login_required(login_url='/login/')
@checar_senha_obrigatoria
def chamada_senhas(request):
    usuario = request.user
    if getattr(usuario, 'empresa', None) is None:
        return render(request, 'chamada.html', {'erro': 'Seu usuário não está vinculado a nenhuma empresa. Configure no painel Admin.'})
    
    filas = Fila.objects.filter(empresa=usuario.empresa, ativo=True)
    return render(request, 'chamada.html', {'filas': filas, 'empresa_nome': usuario.empresa.nome})

@login_required(login_url='/login/')
def listar_senhas(request):
    usuario = request.user
    if not getattr(usuario, 'empresa', None):
        return JsonResponse({'sucesso': False})

    senhas = Senha.objects.filter(
        fila__empresa=usuario.empresa,
        status__in=['EMITIDA', 'CHAMADA', 'ATENDIDA']
    ).annotate(
        ordem_prioridade=Case(
            When(prioridade='P80', then=Value(1)),
            When(prioridade='P', then=Value(2)),
            When(prioridade='N', then=Value(3)),
            output_field=IntegerField(),
        )
    ).order_by('ordem_prioridade', 'data_emissao')

    lista = [{'id': s.id, 'codigo': s.codigo_impresso, 'fila_id': s.fila.id, 'fila_nome': s.fila.nome, 
              'prioridade': s.get_prioridade_display(), 'status': s.status, 
              'hora': timezone.localtime(s.data_emissao).strftime('%H:%M:%S')} for s in senhas]
        
    return JsonResponse({'sucesso': True, 'senhas': lista})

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
                senha.status = 'CHAMADA'
                senha.data_chamada = agora 
                senha.local_chamada = dados.get('local_chamada', 'SALA 1')
            elif acao == 'ATENDER':
                senha.status = 'ATENDIDA'
                senha.nome_paciente = dados.get('nome_paciente')
                senha.usuario_atendimento = request.user
                senha.data_conclusao = agora
            elif acao == 'EXCLUIR':
                senha.status = 'EXCLUIDA'
                senha.justificativa_exclusao = dados.get('justificativa')
                senha.usuario_exclusao = request.user
                senha.data_conclusao = agora

            senha.save()
            return JsonResponse({'sucesso': True})
        except Exception as e:
            return JsonResponse({'sucesso': False, 'erro': str(e)})
    return JsonResponse({'sucesso': False})

@login_required(login_url='/login/')
@checar_senha_obrigatoria
def relatorios(request):
    return render(request, 'relatorios.html')

@csrf_exempt
@login_required(login_url='/login/')
def api_gerar_relatorio(request):
    if request.method == 'POST':
        try:
            dados = json.loads(request.body)
            data_inicio_str = dados.get('data_inicio')
            data_fim_str = dados.get('data_fim')
            tipo = dados.get('tipo')
            
            if not data_inicio_str or not data_fim_str:
                return JsonResponse({'sucesso': False, 'erro': 'As datas de início e fim são obrigatórias.'})

            inicio_dt = datetime.strptime(data_inicio_str, '%Y-%m-%d').date()
            fim_dt = datetime.strptime(data_fim_str, '%Y-%m-%d').date()
            
            inicio_aware = timezone.make_aware(datetime.combine(inicio_dt, time.min))
            fim_aware = timezone.make_aware(datetime.combine(fim_dt, time.max))

            senhas = Senha.objects.filter(
                fila__empresa=request.user.empresa,
                data_emissao__gte=inicio_aware,
                data_emissao__lte=fim_aware
            )
            
            resultados = []
            
            if tipo == 'FILA':
                nome_relatorio = 'Resumo de Atendimentos por Fila'
                filas = Fila.objects.filter(empresa=request.user.empresa)
                for f in filas:
                    q = senhas.filter(fila=f)
                    total = q.count()
                    if total > 0:
                        atendidas = q.filter(status='ATENDIDA').count()
                        excluidas = q.filter(status='EXCLUIDA').count()
                        resultados.append({
                            'Fila': f.nome,
                            'Senhas Emitidas': total,
                            'Atendidas': atendidas,
                            'Excluídas / Evadidas': excluidas
                        })
                    
            elif tipo == 'USUARIO':
                nome_relatorio = 'Produtividade por Atendente'
                usuarios = senhas.filter(status='ATENDIDA').values('usuario_atendimento__first_name', 'usuario_atendimento__username').annotate(total=Count('id')).order_by('-total')
                for u in usuarios:
                    nome = u['usuario_atendimento__first_name'] or u['usuario_atendimento__username'] or 'Desconhecido'
                    resultados.append({
                        'Usuário / Atendente': nome,
                        'Total de Senhas Atendidas': u['total']
                    })
            
            return JsonResponse({
                'sucesso': True, 
                'dados': resultados, 
                'empresa': request.user.empresa.nome,
                'nome_relatorio': nome_relatorio,
                'colunas': list(resultados[0].keys()) if resultados else []
            })
        except Exception as e:
            return JsonResponse({'sucesso': False, 'erro': str(e)})
    return JsonResponse({'sucesso': False})


# --- GESTÃO / BACKOFFICE (Apenas FULL/SUPERUSER) ---

@login_required(login_url='/login/')
@user_passes_test(is_gestor, login_url='/chamada/') # <-- TRAVA DE SEGURANÇA RECOLOCADA
@checar_senha_obrigatoria
def gestao_filas(request):
    empresas = Empresa.objects.all()
    filas = Fila.objects.all().order_by('empresa__nome', 'nome')
    return render(request, 'gestao_filas.html', {'empresas': empresas, 'filas': filas})

@csrf_exempt
@login_required(login_url='/login/')
@user_passes_test(is_gestor, login_url='/chamada/')
def api_salvar_fila(request):
    if request.method == 'POST':
        try:
            dados = json.loads(request.body)
            fila_id = dados.get('id')
            
            if fila_id:
                fila = Fila.objects.get(id=fila_id)
            else:
                fila = Fila()
                
            fila.empresa_id = dados.get('empresa_id')
            fila.nome = dados.get('nome')
            fila.prefixo = dados.get('prefixo')
            fila.numero_inicial = int(dados.get('numero_inicial', 1))
            fila.emite_normal = dados.get('emite_normal', False)
            fila.emite_preferencial = dados.get('emite_preferencial', False)
            fila.emite_preferencial_80 = dados.get('emite_preferencial_80', False)
            fila.ativo = dados.get('ativo', True)
            
            fila.save()
            return JsonResponse({'sucesso': True})
        except Exception as e:
            return JsonResponse({'sucesso': False, 'erro': str(e)})
    return JsonResponse({'sucesso': False})

@csrf_exempt
@login_required(login_url='/login/')
@user_passes_test(is_gestor, login_url='/chamada/')
def api_excluir_fila(request):
    if request.method == 'POST':
        try:
            dados = json.loads(request.body)
            fila = Fila.objects.get(id=dados.get('id'))
            fila.delete()
            return JsonResponse({'sucesso': True})
        except Exception as e:
            return JsonResponse({'sucesso': False, 'erro': str(e)})
    return JsonResponse({'sucesso': False})

@login_required(login_url='/login/')
@user_passes_test(is_gestor, login_url='/chamada/') # <-- TRAVA DE SEGURANÇA RECOLOCADA
@checar_senha_obrigatoria
def gestao_empresas(request):
    empresas = Empresa.objects.all().order_by('nome')
    return render(request, 'gestao_empresas.html', {'empresas': empresas})

@csrf_exempt
@login_required(login_url='/login/')
@user_passes_test(is_gestor, login_url='/chamada/')
def api_salvar_empresa(request):
    if request.method == 'POST':
        try:
            dados = json.loads(request.body)
            emp_id = dados.get('id')
            
            if emp_id:
                empresa = Empresa.objects.get(id=emp_id)
            else:
                empresa = Empresa()
                
            empresa.nome = dados.get('nome').upper()
            empresa.ativo = dados.get('ativo', True)
            
            empresa.save()
            return JsonResponse({'sucesso': True})
        except Exception as e:
            return JsonResponse({'sucesso': False, 'erro': str(e)})
    return JsonResponse({'sucesso': False})

@csrf_exempt
@login_required(login_url='/login/')
@user_passes_test(is_gestor, login_url='/chamada/')
def api_excluir_empresa(request):
    if request.method == 'POST':
        try:
            dados = json.loads(request.body)
            empresa = Empresa.objects.get(id=dados.get('id'))
            empresa.delete()
            return JsonResponse({'sucesso': True})
        except Exception as e:
            return JsonResponse({'sucesso': False, 'erro': str(e)})
    return JsonResponse({'sucesso': False})

@login_required(login_url='/login/')
@user_passes_test(is_gestor, login_url='/chamada/') # <-- TRAVA DE SEGURANÇA RECOLOCADA
@checar_senha_obrigatoria
def gestao_usuarios(request):
    empresas = Empresa.objects.filter(ativo=True)
    usuarios = Usuario.objects.all().order_by('first_name', 'username')
    return render(request, 'gestao_usuarios.html', {'usuarios': usuarios, 'empresas': empresas})

@csrf_exempt
@login_required(login_url='/login/')
@user_passes_test(is_gestor, login_url='/chamada/')
def api_salvar_usuario(request):
    if request.method == 'POST':
        try:
            dados = json.loads(request.body)
            user_id = dados.get('id')
            username = dados.get('username')
            
            if not user_id and Usuario.objects.filter(username=username).exists():
                return JsonResponse({'sucesso': False, 'erro': 'Este Nome de Login já está em uso.'})
            
            if user_id:
                user = Usuario.objects.get(id=user_id)
            else:
                user = Usuario()
                user.password = make_password('mudar@123')
                user.precisa_alterar_senha = True
                
            user.username = username
            user.first_name = dados.get('first_name', '')
            user.last_name = dados.get('last_name', '')
            user.cpf = dados.get('cpf', '')
            user.perfil = dados.get('perfil', 'PADRAO')
            user.is_active = dados.get('is_active', True)
            
            if user.perfil == 'ADMIN' or user.perfil == 'FULL':
                user.is_staff = True
            else:
                user.is_staff = False
            
            emp_id = dados.get('empresa_id')
            if emp_id:
                user.empresa_id = emp_id
            else:
                user.empresa = None
                
            dt_nasc = dados.get('data_nascimento')
            user.data_nascimento = dt_nasc if dt_nasc else None

            user.save()
            return JsonResponse({'sucesso': True})
        except Exception as e:
            return JsonResponse({'sucesso': False, 'erro': str(e)})
    return JsonResponse({'sucesso': False})

@csrf_exempt
@login_required(login_url='/login/')
@user_passes_test(is_gestor, login_url='/chamada/')
def api_excluir_usuario(request):
    if request.method == 'POST':
        try:
            dados = json.loads(request.body)
            user_id = dados.get('id')
            
            if request.user.id == int(user_id):
                return JsonResponse({'sucesso': False, 'erro': 'Você não pode excluir o seu próprio usuário.'})
                
            user = Usuario.objects.get(id=user_id)
            user.delete()
            return JsonResponse({'sucesso': True})
        except Exception as e:
            return JsonResponse({'sucesso': False, 'erro': str(e)})
    return JsonResponse({'sucesso': False})

@csrf_exempt
@login_required(login_url='/login/')
@user_passes_test(is_gestor, login_url='/chamada/')
def api_resetar_senha(request):
    if request.method == 'POST':
        try:
            dados = json.loads(request.body)
            user = Usuario.objects.get(id=dados.get('id'))
            
            user.password = make_password('mudar@123')
            user.precisa_alterar_senha = True
            user.save()
            
            return JsonResponse({'sucesso': True})
        except Exception as e:
            return JsonResponse({'sucesso': False, 'erro': str(e)})
    return JsonResponse({'sucesso': False})


# --- CONTA E SEGURANÇA ---
@login_required(login_url='/login/')
def alterar_senha(request):
    erro = None
    if request.method == 'POST':
        senha = request.POST.get('nova_senha')
        confirmacao = request.POST.get('confirma_senha')

        if senha != confirmacao:
            erro = 'As senhas digitadas não coincidem.'
        elif len(senha) < 8 or not re.search(r"[a-z]", senha) or not re.search(r"[A-Z]", senha) or not re.search(r"[0-9]", senha) or not re.search(r"[!@#$%^&*(),.?\":{}|<>]", senha):
            erro = 'A senha não atende aos requisitos mínimos de segurança.'
        else:
            user = request.user
            user.set_password(senha)
            user.precisa_alterar_senha = False
            user.save()
            update_session_auth_hash(request, user)
            return redirect('chamada_senhas')

    return render(request, 'alterar_senha.html', {'erro': erro})