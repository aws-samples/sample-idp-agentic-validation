<!-- SPDX-License-Identifier: Apache-2.0 -->
# doc-validator: recepción inteligente de documentos

## Situación

Muchas empresas reciben documentos de sus clientes, proveedores o solicitantes para iniciar un
proceso: abrir una cuenta, aprobar un crédito, registrar un proveedor, contratar una póliza o
cumplir una auditoría. Los documentos llegan por un portal, una app o un correo, y alguien del
equipo los revisa uno por uno.

La escena se repite en banca, seguros, salud, gobierno y en las áreas de compras y de recursos
humanos de cualquier empresa:

- un cliente sube una página en blanco, un formulario sin llenar o una foto del celular que no es
  el documento;
- otro sube un extracto bancario donde se pedía un informe de auditoría;
- un analista copia a mano nombres, direcciones, fechas y montos a otro sistema;
- el error se descubre días después, cuando el expediente llega a revisión, y hay que volver a
  pedir el documento.

## Problema

- **Tiempo perdido.** Una parte del trabajo de los analistas se va en descartar documentos que no
  sirven y en pedirlos de nuevo.
- **Procesos lentos.** Cada documento equivocado agrega días de ida y vuelta con el cliente.
- **Mala experiencia del cliente.** El cliente se entera tarde de que algo estaba mal.
- **Errores de transcripción** al pasar los datos a mano de un sistema a otro.
- **Soluciones a la medida que no escalan.** Cada empresa pide sus propios tipos de documento, su
  propio sistema de inicio de sesión, sus propios canales de aviso (correo, WhatsApp, SMS, sistemas
  internos) y su propia marca. Construir una solución distinta para cada una es caro y lento.

## Objetivo

Una solución lista para usar, que cualquier empresa pueda instalar en su propia cuenta de AWS y
adaptar sin programar, que:

1. **avise al instante** si un documento no tiene contenido, antes de que llegue a un analista;
2. **confirme** que cada documento sea del tipo que se pidió;
3. **extraiga** automáticamente la información importante;
4. **notifique** los resultados por los canales que la empresa ya usa;
5. **se presente con la marca** de cada empresa.

## Qué se hizo

- **Revisión instantánea, sin IA, de lo que no sirve.** Al terminar la subida, el sistema detecta
  en segundos páginas en blanco, formularios vacíos y fotos que no son documentos. El cliente puede
  corregir en ese momento, sin esperar a un analista.
- **Validación e información con IA.** Un agente de IA confirma el tipo de cada documento y
  devuelve lo que contiene: personas, direcciones, empresas, fechas, montos, los datos propios de
  cada tipo y un resumen. Si no está seguro, manda el documento a revisión de una persona en lugar
  de rechazarlo.
- **Un portal para configurarlo todo sin programar.** El equipo del negocio:
  - define sus tipos de documento, por ejemplo extractos, identificaciones, minutas o auditorías;
  - sube ejemplos y plantillas para que el sistema aprenda cómo se ve cada uno;
  - elige su sistema de inicio de sesión, por ejemplo Auth0 o el que ya tenga en AWS;
  - decide qué canal recibe cada aviso;
  - aplica su logo, su color y su idioma (español o inglés).
- **Integración simple.** Los sistemas de la empresa envían hasta 20 documentos en una sola
  solicitud y reciben el resultado de cada uno. Cada resultado se publica también como un evento
  al que cualquier otra aplicación se puede suscribir.
- **Seguridad y costo bajo.** Nada queda expuesto sin autenticación, y los documentos se guardan
  cifrados y se borran solos después de un plazo. La solución es serverless: se paga por uso y el
  costo fijo sin uso ronda los USD 10 al mes.
- **Calidad controlada.** Antes de cada actualización, el sistema se prueba con cientos de
  documentos sintéticos. Si la detección empeora, la actualización no se publica.

## Resultados

- **Detección de documentos sin contenido:** en las pruebas con documentos sintéticos detectó el
  100% (84 de 84) y no rechazó ninguno de los 38 documentos válidos. La meta era 95%.
- **Instalación en una cuenta nueva** en menos de una hora, con unos pocos comandos.
- **Configuración sin programar.** Tipos de documento, inicio de sesión, avisos y marca se
  cambian desde el portal y aplican en minutos.
- **Integración comprobada con un proveedor de identidad externo (Auth0).** La API solo responde a
  quien presenta un token válido.
- **Una sola solución para muchas empresas.** El mismo producto se adapta a cada cliente sin
  desarrollo adicional.

## Próximos pasos

1. Hacer una prueba piloto con documentos reales de un proceso de negocio y medir el tiempo que
   ahorra el equipo de revisión.
2. Conectar los avisos a los canales de la empresa, por ejemplo correo y WhatsApp.
3. Definir con el negocio qué datos extraídos se cargan automáticamente en sus sistemas.
