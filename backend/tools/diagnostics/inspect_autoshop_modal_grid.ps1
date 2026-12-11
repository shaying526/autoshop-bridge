param(
 [Parameter(Mandatory=$true)][long]$Main,
 [Parameter(Mandatory=$true)][int]$ProcessId,
 [Parameter(Mandatory=$true)][string]$Project,
 [Parameter(Mandatory=$true)][long]$Dialog,
 [Parameter(Mandatory=$true)][long]$Grid,
 [Parameter(Mandatory=$true)][string]$ExpectedTitle
)
# Maintainer-only raw MSAA observation; no input, selection or default actions.
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=New-Object Text.UTF8Encoding($false)
try {
 Add-Type -AssemblyName Accessibility
 Add-Type -ReferencedAssemblies Accessibility,System.Web.Extensions -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text;
using System.Web.Script.Serialization;
using Accessibility;

public static class ModalGridProbe {
 delegate bool Callback(IntPtr h,IntPtr p);
 [DllImport("user32.dll")] static extern bool EnumWindows(Callback callback,IntPtr p);
 [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr h,out uint p);
 [DllImport("user32.dll")] static extern IntPtr GetWindow(IntPtr h,uint command);
 [DllImport("user32.dll")] static extern bool IsWindow(IntPtr h);
 [DllImport("user32.dll")] static extern bool IsWindowEnabled(IntPtr h);
 [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr h);
 [DllImport("user32.dll")] static extern bool IsChild(IntPtr parent,IntPtr h);
 [DllImport("user32.dll",CharSet=CharSet.Unicode)] static extern int GetWindowText(IntPtr h,StringBuilder s,int n);
 [DllImport("user32.dll",CharSet=CharSet.Unicode)] static extern int GetClassName(IntPtr h,StringBuilder s,int n);
 [DllImport("oleacc.dll")] static extern int AccessibleObjectFromWindow(IntPtr h,uint id,ref Guid iid,[MarshalAs(UnmanagedType.Interface)]out IAccessible obj);
 [DllImport("oleacc.dll")] static extern int AccessibleChildren(IAccessible obj,int start,int count,[Out,MarshalAs(UnmanagedType.LPArray,SizeParamIndex=2)]object[] children,out int obtained);
 const int MaxNodes=5000,MaxDepth=12,MaxText=65536;
 static string Text(IntPtr h,bool cls) {
  var s=new StringBuilder(cls?256:8192);
  int length=cls?GetClassName(h,s,s.Capacity):GetWindowText(h,s,s.Capacity);
  if(length>=s.Capacity-1)throw new Exception("Window identity may be truncated");
  return s.ToString();
 }
 static bool SamePid(IntPtr h,int pid) {uint actual;GetWindowThreadProcessId(h,out actual);return actual==pid;}
 static string Validate(IntPtr main,IntPtr dialog,IntPtr grid,int pid,string project,string expectedTitle) {
  if(main==IntPtr.Zero || dialog==IntPtr.Zero || grid==IntPtr.Zero || main==dialog || dialog==grid || main==grid)throw new Exception("Invalid window identities");
  if(!String.Equals(Process.GetProcessById(pid).ProcessName,"AutoShop",StringComparison.OrdinalIgnoreCase))throw new Exception("Selected process is not AutoShop");
  if(!IsWindow(main) || !SamePid(main,pid) || GetWindow(main,4)!=IntPtr.Zero)throw new Exception("Main identity changed");
  string title=Text(main,false);
  if(!(title.StartsWith("AutoShop V4.11.0.5  ",StringComparison.Ordinal) ||
       title.StartsWith("AutoShop V4.12.0.3  ",StringComparison.Ordinal)) ||
    !(title.EndsWith("  "+project,StringComparison.OrdinalIgnoreCase) || title.IndexOf("  "+project+" - [",StringComparison.OrdinalIgnoreCase)>=0))throw new Exception("Project/version title differs");
  if(IsWindowEnabled(main))throw new Exception("Expected disabled modal owner");
  var dialogs=new List<IntPtr>();
  if(!EnumWindows(delegate(IntPtr h,IntPtr unused) {
   if(SamePid(h,pid) && GetWindow(h,4)==main && IsWindowVisible(h) && Text(h,true)=="#32770")dialogs.Add(h);
   return true;
  },IntPtr.Zero))throw new Exception("Dialog enumeration failed");
  if(dialogs.Count!=1 || dialogs[0]!=dialog || Text(dialog,false)!=expectedTitle || !IsWindowEnabled(dialog))throw new Exception("Expected one exact owned modal dialog");
  if(!IsWindow(grid) || !SamePid(grid,pid) || !IsChild(dialog,grid) || Text(grid,true)!="VSFlexGrid8N" || !IsWindowVisible(grid))throw new Exception("Modal grid identity differs");
  return title;
 }
 static object Field(Func<object> read,string name,Dictionary<string,object> errors) {
  try {
   object value=read();string text=value as string;
   if(text!=null && text.Length>MaxText)throw new Exception("MSAA text exceeds limit");
   return value;
  } catch(COMException e) {errors[name]=e.ErrorCode.ToString("X8");return null;}
 }
 static void Walk(IAccessible parent,object id,List<int> path,List<Dictionary<string,object>> nodes) {
  if(path.Count>MaxDepth || nodes.Count>=MaxNodes)throw new Exception("Modal grid tree exceeds bounds");
  var errors=new Dictionary<string,object>();
  object role=Field(delegate{return Convert.ToInt32(parent.get_accRole(id));},"role",errors);
  object name=Field(delegate{return parent.get_accName(id);},"name",errors);
  object value=Field(delegate{return parent.get_accValue(id);},"value",errors);
  object state=Field(delegate{return Convert.ToInt32(parent.get_accState(id));},"state",errors);
  object rectangle=Field(delegate{int x,y,w,h;parent.accLocation(out x,out y,out w,out h,id);return new int[]{x,y,w,h};},"rect",errors);
  nodes.Add(new Dictionary<string,object>{{"child_path",path.ToArray()},{"child_id",(int)id},
   {"role",role},{"name",name},{"value",value},{"state",state},{"rect",rectangle},{"errors",errors}});
  IAccessible nested=(int)id==0?parent:Field(delegate{return parent.get_accChild(id);},"children",errors) as IAccessible;
  if(nested==null)return;
  int count=nested.accChildCount;
  if(count<0 || count>MaxNodes || count>MaxNodes-nodes.Count)throw new Exception("Modal grid child count exceeds bounds");
  object[] children=new object[count];int obtained;
  if(count==0)return;
  Marshal.ThrowExceptionForHR(AccessibleChildren(nested,0,count,children,out obtained));
  if(obtained!=count)throw new Exception("Modal grid child enumeration incomplete");
  for(int i=0;i<count;i++) {
   var next=new List<int>(path);next.Add(i);
   if(children[i] is int)Walk(nested,children[i],next,nodes);
   else if(children[i] is IAccessible)Walk((IAccessible)children[i],0,next,nodes);
   else throw new Exception("Unknown MSAA child representation");
  }
 }
 static List<Dictionary<string,object>> Snapshot(IntPtr grid) {
  Guid iid=new Guid("618736e0-3c3d-11cf-810c-00aa00389b71");IAccessible root;
  Marshal.ThrowExceptionForHR(AccessibleObjectFromWindow(grid,0xfffffffc,ref iid,out root));
  if(root==null)throw new Exception("Missing modal grid accessibility root");
  var nodes=new List<Dictionary<string,object>>();Walk(root,0,new List<int>(),nodes);return nodes;
 }
 public static object Read(long mainValue,long dialogValue,long gridValue,int pid,string project,string expectedTitle) {
  IntPtr main=new IntPtr(mainValue),dialog=new IntPtr(dialogValue),grid=new IntPtr(gridValue);
  string title=Validate(main,dialog,grid,pid,project,expectedTitle);
  var first=Snapshot(grid);
  if(Validate(main,dialog,grid,pid,project,expectedTitle)!=title)throw new Exception("Main title changed");
  var second=Snapshot(grid);
  if(Validate(main,dialog,grid,pid,project,expectedTitle)!=title)throw new Exception("Main title changed");
  var json=new JavaScriptSerializer();json.MaxJsonLength=8*1024*1024;
  if(json.Serialize(first)!=json.Serialize(second))throw new Exception("Modal grid changed during observation");
  return new Dictionary<string,object>{{"schema",1},{"status","modal_grid_snapshot"},
   {"read_only",true},{"stable_two_reads",true},{"complete_logic_read",false},{"parameter_semantics_validated",false},
   {"main",mainValue},{"dialog",dialogValue},{"grid",gridValue},{"pid",pid},{"project",project},{"expected_title",expectedTitle},
   {"scope","raw_current_modal_grid_accessibility"},{"rectangle","screen_x_y_width_height"},{"nodes",second}};
 }
}
'@
 $value=[ModalGridProbe]::Read($Main,$Dialog,$Grid,$ProcessId,$Project,$ExpectedTitle)
 $json=@{status='ok';result=$value}|ConvertTo-Json -Depth 20 -Compress
 if([Text.Encoding]::UTF8.GetByteCount($json) -gt 8*1024*1024){throw 'Modal grid output exceeds 8 MiB'}
 Write-Output $json
} catch {
 @{status='error';error=$_.Exception.Message}|ConvertTo-Json -Compress
 exit 1
}
